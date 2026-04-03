import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time as time_module
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from yt_dlp import YoutubeDL

from .cv_hud_reader import get_dota2_hud_reader
from .disciplines import DISCIPLINES
from .models import (
    DetectedEvent,
    EventDispute,
    EventDisputeVote,
    Lobby,
    LobbyMember,
    LobbyState,
    PredictionSubmission,
    PredictionTemplate,
    ScoreLedger,
    User,
)


YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com"}
RUTUBE_HOSTS = {"rutube.ru", "www.rutube.ru", "rutube.sport", "www.rutube.sport"}

_LOCAL_VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".mov"}

# При каждом изменении логики извлечения кадров / HUD-vision: +1 к BUILD и обновите BUILT_AT на текущие
# локальные дату/время с часовым поясом (ISO 8601, смещение в конце, напр. +03:00). Синхронизируйте с корневым README.md.
FRAME_EXTRACT_BUILD = 108
FRAME_EXTRACT_BUILT_AT = "2026-04-03T22:56:12+11:00"

# Dota2 match timer (MM:SS countdown) is physically bounded.
DOTA2_MAX_CLOCK_SEC = 10 * 60 * 60  # 10h practical upper bound

_last_frame_extract_hint: str = ""
_rapidocr_engine = None

# Dota2 match timer digit templates (CV-first classifier).
# Bootstrap templates when we have a trusted MM:SS (OCR/LLM),
# then classify timer digits deterministically via cosine similarity.
_timer_digit_templates: dict[int, list] = {i: [] for i in range(10)}
_TIMER_TEMPLATE_MIN_PER_DIGIT = 3
_TIMER_TEMPLATE_MAX_PER_DIGIT = 12
_timer_templates_ready = False
_timer_templates_preloaded = False
_last_timer_template_ollama_collect: float = 0.0
_TIMER_TEMPLATE_OLLAMA_COOLDOWN_SEC = 8.0


def consume_last_frame_extract_hint() -> str:
    global _last_frame_extract_hint
    s = _last_frame_extract_hint
    _last_frame_extract_hint = ""
    return s


def reset_timer_digit_templates() -> None:
    global _timer_digit_templates, _timer_templates_ready, _timer_templates_preloaded
    global _last_timer_template_ollama_collect
    _timer_digit_templates = {i: [] for i in range(10)}
    _timer_templates_ready = False
    _timer_templates_preloaded = False
    _last_timer_template_ollama_collect = 0.0


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def is_local_media_url(url: str) -> bool:
    try:
        p = urlparse(url)
    except Exception:
        return False
    if p.scheme not in {"http", "https"}:
        return False
    host = p.netloc.lower().split(":")[0]
    if host not in ("localhost", "127.0.0.1"):
        return False
    return p.path.startswith("/media/")


def resolve_local_media_file(page_url: str) -> str | None:
    """http://localhost:8088/media/foo.mp4 -> абсолютный путь в local_video/foo.mp4"""
    try:
        p = urlparse(page_url)
    except Exception:
        return None
    host = p.netloc.lower().split(":")[0]
    if host not in ("localhost", "127.0.0.1"):
        return None
    if not p.path.startswith("/media/"):
        return None
    rel = p.path[len("/media/") :].lstrip("/")
    if not rel or ".." in rel.replace("\\", "/"):
        return None
    root = (project_root() / "local_video").resolve()
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if target.is_file() and target.suffix.lower() in _LOCAL_VIDEO_EXTS:
        return str(target)
    return None


def _ffmpeg_executable() -> str | None:
    """Путь к ffmpeg (env -> проектные tools -> PATH)."""
    for key in ("FFMPEG_PATH", "FFMPEG_BINARY"):
        raw = (os.environ.get(key) or "").strip().strip('"')
        if raw:
            p = Path(raw)
            if p.is_file():
                return str(p.resolve())
    root = project_root()
    for cand in (
        root / "backend" / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
        root / "backend" / "tools" / "ffmpeg" / "bin" / "ffmpeg",
        root / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
        root / "tools" / "ffmpeg" / "bin" / "ffmpeg",
    ):
        if cand.is_file():
            return str(cand.resolve())
    for name in ("ffmpeg", "ffmpeg.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _ffprobe_executable() -> str | None:
    for key in ("FFPROBE_PATH", "FFPROBE_BINARY"):
        raw = (os.environ.get(key) or "").strip().strip('"')
        if raw:
            p = Path(raw)
            if p.is_file():
                return str(p.resolve())
    root = project_root()
    for cand in (
        root / "backend" / "tools" / "ffmpeg" / "bin" / "ffprobe.exe",
        root / "backend" / "tools" / "ffmpeg" / "bin" / "ffprobe",
        root / "tools" / "ffmpeg" / "bin" / "ffprobe.exe",
        root / "tools" / "ffmpeg" / "bin" / "ffprobe",
    ):
        if cand.is_file():
            return str(cand.resolve())
    for name in ("ffprobe", "ffprobe.exe"):
        found = shutil.which(name)
        if found:
            return found
    ff = _ffmpeg_executable()
    if ff:
        parent = Path(ff).resolve().parent
        for cand in ("ffprobe.exe", "ffprobe"):
            alt = parent / cand
            if alt.is_file():
                return str(alt)
    return None


def ffprobe_duration_seconds(path: str) -> float | None:
    exe = _ffprobe_executable()
    if not exe:
        return None
    try:
        r = subprocess.run(
            [
                exe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return float(r.stdout.strip())
    except Exception:
        return None


def extract_frame_from_local_file(abs_path: str, seek: int, vf: str | None = None) -> bytes | None:
    global _last_frame_extract_hint
    exe = _ffmpeg_executable()
    if not exe:
        _last_frame_extract_hint = (
            "ffmpeg не найден. Положите бинарники в backend/tools/ffmpeg/bin "
            "(ffmpeg.exe + ffprobe.exe), добавьте в PATH или задайте FFMPEG_PATH."
        )
        return None

    seek = max(0, int(seek))
    path_arg = str(Path(abs_path).resolve())
    h, m, s = seek // 3600, (seek % 3600) // 60, seek % 60
    tcode = f"{h:02d}:{m:02d}:{s:02d}"
    tail_v = [
        "-map",
        "0:v:0",
        *([] if not vf else ["-vf", vf]),
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-c:v",
        "png",
        "pipe:1",
    ]
    tail_plain = [*([] if not vf else ["-vf", vf]), "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "pipe:1"]
    attempts: list[list[str]] = [
        ["-hide_banner", "-loglevel", "error", "-i", path_arg, "-ss", tcode, *tail_v],
        ["-hide_banner", "-loglevel", "error", "-i", path_arg, "-ss", str(float(seek)), *tail_v],
        ["-hide_banner", "-loglevel", "error", "-ss", str(seek), "-i", path_arg, *tail_v],
        ["-hide_banner", "-loglevel", "error", "-ss", tcode, "-i", path_arg, *tail_v],
        ["-hide_banner", "-loglevel", "error", "-i", path_arg, "-ss", tcode, *tail_plain],
    ]

    def _is_png(b: bytes | None) -> bool:
        return bool(b and len(b) > 24 and b[:8] == b"\x89PNG\r\n\x1a\n")

    last_err = ""

    for args in attempts:
        cmd = [exe, *args]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=25)
            if proc.returncode == 0 and _is_png(proc.stdout):
                _last_frame_extract_hint = ""
                return proc.stdout
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            if not err and proc.stdout and not _is_png(proc.stdout):
                err = f"не PNG ({len(proc.stdout or b'')} байт)"
            last_err = err or f"code {proc.returncode}"
        except subprocess.TimeoutExpired:
            last_err = "timeout 25s"
        except OSError as e:
            last_err = str(e)
            break
        except Exception as e:
            last_err = str(e)

    # Slow fallback to file output only if pipe mode failed.
    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=".png", prefix="aigame-frame-")
        os.close(fd)
        for mid in (
            ["-hide_banner", "-loglevel", "error", "-y", "-ss", str(seek), "-i", path_arg, "-frames:v", "1", tmp_path],
            ["-hide_banner", "-loglevel", "error", "-y", "-i", path_arg, "-ss", tcode, "-frames:v", "1", tmp_path],
        ):
            try:
                proc = subprocess.run(mid, capture_output=True, timeout=40)
                if proc.returncode == 0 and os.path.isfile(tmp_path):
                    with open(tmp_path, "rb") as f:
                        blob = f.read()
                    if _is_png(blob):
                        _last_frame_extract_hint = ""
                        return blob
                err = (proc.stderr or b"").decode("utf-8", "replace").strip()
                last_err = err or f"file_out code {proc.returncode}"
            except subprocess.TimeoutExpired:
                last_err = "timeout 40s (tmp file)"
            except Exception as e:
                last_err = str(e)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    _last_frame_extract_hint = (
        f"ffmpeg build={FRAME_EXTRACT_BUILD} ({Path(path_arg).name} @ {seek}s): {last_err[:450]}"
    )
    return None


def ytdlp_argv_prefix() -> list[str]:
    """Windows: в CMD `python` часто — заглушка Store; сначала ищем yt-dlp.exe в PATH."""
    for name in ("yt-dlp", "yt-dlp.exe"):
        found = shutil.which(name)
        if found:
            return [found]
    return [sys.executable, "-m", "yt_dlp"]


def ollama_base_url() -> str:
    """
    База без суффикса /api/*, например http://127.0.0.1:11434.
    OLLAMA_URL может быть полным путём к /api/generate — обрежем хвост.
    """
    raw = (os.getenv("OLLAMA_URL") or os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434").strip().rstrip("/")
    if not raw:
        raw = "http://127.0.0.1:11434"
    lower = raw.lower()
    for suffix in (
        "/api/generate",
        "/api/chat",
        "/v1/chat/completions",
        "/v1/completions",
    ):
        if lower.endswith(suffix):
            raw = raw[: -len(suffix)].rstrip("/")
            lower = raw.lower()
    if lower.endswith("/api"):
        raw = raw[:-4].rstrip("/")
    return raw or "http://127.0.0.1:11434"


def _ollama_request_error_note(exc: BaseException) -> str:
    if isinstance(exc, HTTPError):
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:280]
        except Exception:
            pass
        if exc.code == 404:
            model = os.getenv("OLLAMA_VISION_MODEL", "llava")
            return (
                f"HTTP 404: нет маршрута или модели. База сейчас: {ollama_base_url()} "
                f"(OLLAMA_URL должен быть вроде http://127.0.0.1:11434 без лишнего пути). "
                f"Vision-модель: {model} — выполните `ollama pull {model}` и проверьте `ollama list`. "
                f"Ответ сервера: {body or exc.reason}"
            )
        return f"HTTP {exc.code}: {body or exc.reason}"
    if isinstance(exc, URLError):
        return f"URL error: {exc.reason}"
    return str(exc)


def _parse_llm_json_text(text: str) -> dict | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```\w*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```\s*$", "", cleaned)
    try:
        out = json.loads(cleaned)
        return out if isinstance(out, dict) else None
    except Exception:
        pass
    brace = re.search(r"\{[\s\S]*\}", cleaned)
    if brace:
        try:
            out = json.loads(brace.group(0))
            return out if isinstance(out, dict) else None
        except Exception:
            return None
    return None


def call_ollama_vision_json(
    prompt: str,
    image_bytes: bytes,
    model: str,
    *,
    use_format_json: bool = True,
) -> tuple[dict | None, str]:
    """
    Vision + JSON: сначала /api/chat (актуальный путь для LLaVA и др. в Ollama), затем /api/generate.
    """
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    base = ollama_base_url()
    options = {"temperature": 0.0, "top_p": 1.0}
    try:
        ollama_timeout_sec = int(os.getenv("OLLAMA_TIMEOUT_SEC", "8"))
    except ValueError:
        ollama_timeout_sec = 18
    ollama_timeout_sec = max(5, min(90, ollama_timeout_sec))

    chat_body: dict = {
        "model": model,
        "messages": [{"role": "user", "content": prompt, "images": [b64]}],
        "stream": False,
        "options": options,
    }
    if use_format_json:
        chat_body["format"] = "json"

    chat_note = ""
    try:
        req = Request(
            f"{base}/api/chat",
            data=json.dumps(chat_body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=ollama_timeout_sec) as response:
            data = json.loads(response.read().decode("utf-8"))
        content = (data.get("message") or {}).get("content") or ""
        parsed = _parse_llm_json_text(str(content))
        if parsed is not None:
            return parsed, "ok"
        chat_note = f"chat_unparsed({content[:120]!r})"
    except Exception as chat_exc:
        chat_note = f"chat_exc({_ollama_request_error_note(chat_exc)})"

    gen_body: dict = {
        "model": model,
        "prompt": prompt,
        "images": [b64],
        "stream": False,
        "options": options,
    }
    if use_format_json:
        gen_body["format"] = "json"
    try:
        req = Request(
            f"{base}/api/generate",
            data=json.dumps(gen_body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=ollama_timeout_sec) as response:
            data = json.loads(response.read().decode("utf-8"))
        raw = data.get("response", "{}")
        parsed = _parse_llm_json_text(str(raw))
        if parsed is not None:
            return parsed, "ok"
        return None, f"invalid_ollama_response; {chat_note}"
    except Exception as gen_exc:
        return None, f"ollama_generate: {_ollama_request_error_note(gen_exc)}; {chat_note}"


def is_valid_youtube_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.netloc.lower() not in YOUTUBE_HOSTS:
        return False
    return bool(re.search(r"(watch\?v=|youtu\.be/)", url))


def is_supported_video_url(url: str) -> bool:
    if is_local_media_url(url):
        return resolve_local_media_file(url) is not None
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = parsed.netloc.lower()
    if host in YOUTUBE_HOSTS:
        return bool(re.search(r"(watch\?v=|youtu\.be/)", url))
    if host in RUTUBE_HOSTS:
        return "/video/" in parsed.path
    return False


def detect_discipline_from_url_heuristic(url: str) -> tuple[str, float, str]:
    normalized = url.lower()
    for key, cfg in DISCIPLINES.items():
        if any(keyword in normalized for keyword in cfg.get("url_keywords", [])):
            return key, 0.65, f"url keyword matched {key}"
    return "unknown", 0.2, "no stable markers found"


def detect_discipline_from_text_heuristic(text: str) -> tuple[str, float, str]:
    normalized = text.lower()
    keyword_map = {
        "dota2": [
            "dota",
            "dota2",
            "дота",
            "интернешнл",
            "international",
            "ti",
            "midas mode",
            "dreamleague",
            "esl one",
        ],
        "football": [
            "football",
            "soccer",
            "футбол",
            "рпл",
            "премьер-лига",
            "uefa",
            "fifa",
            "матч",
            "гол",
            "обзор матча",
            "лига чемпионов",
        ],
    }
    for discipline, keywords in keyword_map.items():
        if any(word in normalized for word in keywords):
            return discipline, 0.72, f"text keyword matched {discipline}"
    return "unknown", 0.2, "no text markers found"


def get_or_create_lobby(db: Session) -> LobbyState:
    lobby = db.get(LobbyState, 1)
    if not lobby:
        lobby = LobbyState(id=1, status="idle", active_users_count=0)
        db.add(lobby)
        db.commit()
        db.refresh(lobby)
    return lobby


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def delete_lobby_if_no_members(db: Session, lobby_id: str) -> bool:
    """Удалить лобби, если в нём нет участников (включая статус playing). Очищает связанные строки."""
    lid = str(lobby_id)
    if db.query(LobbyMember).filter(LobbyMember.lobby_id == lid).count() > 0:
        return False
    lobby = db.get(Lobby, lid)
    if lobby is None:
        return False

    sub_ids = [r[0] for r in db.query(PredictionSubmission.id).filter(PredictionSubmission.lobby_id == lid).all()]
    dispute_filter = [EventDispute.lobby_id == lid]
    if sub_ids:
        dispute_filter.append(EventDispute.submission_id.in_(sub_ids))
    dispute_ids = [d[0] for d in db.query(EventDispute.id).filter(or_(*dispute_filter)).all()]
    if dispute_ids:
        db.query(EventDisputeVote).filter(EventDisputeVote.dispute_id.in_(dispute_ids)).delete(synchronize_session=False)
        db.query(EventDispute).filter(EventDispute.id.in_(dispute_ids)).delete(synchronize_session=False)
    db.query(PredictionSubmission).filter(PredictionSubmission.lobby_id == lid).delete(synchronize_session=False)
    db.query(PredictionTemplate).filter(PredictionTemplate.lobby_id == lid).delete(synchronize_session=False)
    db.query(DetectedEvent).filter(DetectedEvent.lobby_id == lid).delete(synchronize_session=False)
    db.query(ScoreLedger).filter(ScoreLedger.lobby_id == lid).update({ScoreLedger.lobby_id: None}, synchronize_session=False)
    db.delete(lobby)
    db.commit()
    return True


def clear_lobby_members_and_delete_lobby(db: Session, lobby_id: str) -> bool:
    """Убрать всех участников и удалить лобби (каскад как в delete_lobby_if_no_members). Идемпотентно."""
    lid = str(lobby_id)
    db.query(LobbyMember).filter(LobbyMember.lobby_id == lid).delete(synchronize_session=False)
    db.commit()
    return delete_lobby_if_no_members(db, lid)


def lobby_scores_by_user_id(db: Session, lobby_id: str) -> dict[str, int]:
    """Сумма delta в score_ledger только для указанного лобби (по user_id)."""
    lid = str(lobby_id)
    rows = (
        db.query(ScoreLedger.user_id, func.coalesce(func.sum(ScoreLedger.delta), 0))
        .filter(ScoreLedger.lobby_id == lid)
        .group_by(ScoreLedger.user_id)
        .all()
    )
    return {str(uid): int(score) for uid, score in rows}


def create_lobby(db: Session, name: str, max_players: int, playback_mode: str) -> Lobby:
    mode = str(playback_mode or "live_locked").strip().lower()
    if mode not in {"live_locked", "video"}:
        mode = "live_locked"
    row = Lobby(
        name=str(name).strip(),
        max_players=max(2, min(10, int(max_players))),
        status="free",
        playback_mode=mode,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_lobbies_snapshot(db: Session) -> list[dict]:
    lobby_ids = [r[0] for r in db.query(Lobby.id).all()]
    for lid in lobby_ids:
        delete_lobby_if_no_members(db, lid)
    lobbies = db.query(Lobby).order_by(Lobby.created_at.desc()).all()
    out: list[dict] = []
    now = _utcnow()
    for l in lobbies:
        players_count = db.query(LobbyMember).filter(LobbyMember.lobby_id == l.id).count()
        ready_count = (
            db.query(LobbyMember)
            .filter(LobbyMember.lobby_id == l.id)
            .filter(LobbyMember.is_ready.is_(True))
            .count()
        )
        playing_for = 0
        if l.started_at:
            playing_for = max(0, int((now - l.started_at.replace(tzinfo=timezone.utc)).total_seconds()))
        out.append(
            {
                "lobby_id": l.id,
                "name": l.name,
                "max_players": int(l.max_players),
                "players_count": int(players_count),
                "ready_count": int(ready_count),
                "status": l.status,
                "playback_mode": l.playback_mode,
                "playing_for_sec": int(playing_for),
                "can_join": l.status != "playing" and players_count < int(l.max_players),
            }
        )
    return out


def get_user_lobby_member(db: Session, user_id: str) -> LobbyMember | None:
    return (
        db.query(LobbyMember)
        .filter(LobbyMember.user_id == str(user_id))
        .order_by(LobbyMember.joined_at.desc())
        .first()
    )


def get_user_lobby(db: Session, user_id: str) -> Lobby | None:
    m = get_user_lobby_member(db, user_id)
    if not m:
        return None
    return db.get(Lobby, m.lobby_id)


def set_member_connection_state(db: Session, user_id: str, state: str) -> None:
    m = get_user_lobby_member(db, user_id)
    if not m:
        return
    m.connection_state = state
    m.last_seen_at = _utcnow()
    db.commit()


def join_lobby(db: Session, lobby_id: str, user_id: str) -> tuple[Lobby, LobbyMember]:
    lobby = db.get(Lobby, lobby_id)
    if not lobby:
        raise ValueError("lobby_not_found")
    if lobby.status == "playing":
        raise ValueError("lobby_playing")
    # Keep one active membership per user across all lobbies.
    stale_memberships = db.query(LobbyMember).filter(LobbyMember.user_id == str(user_id)).all()
    pruned_lobby_ids: set[str] = set()
    for row in stale_memberships:
        if row.lobby_id != lobby_id:
            pruned_lobby_ids.add(str(row.lobby_id))
            db.delete(row)
    if stale_memberships:
        db.commit()
    for old_lid in pruned_lobby_ids:
        delete_lobby_if_no_members(db, old_lid)
    players_count = db.query(LobbyMember).filter(LobbyMember.lobby_id == lobby_id).count()
    if players_count >= int(lobby.max_players):
        raise ValueError("lobby_full")
    member = (
        db.query(LobbyMember)
        .filter(LobbyMember.lobby_id == lobby_id)
        .filter(LobbyMember.user_id == str(user_id))
        .first()
    )
    if not member:
        member = LobbyMember(lobby_id=lobby_id, user_id=str(user_id), is_ready=False, connection_state="online")
        db.add(member)
    else:
        member.connection_state = "online"
    member.last_seen_at = _utcnow()
    db.commit()
    db.refresh(member)
    return lobby, member


def leave_lobby(db: Session, user_id: str) -> str | None:
    memberships = db.query(LobbyMember).filter(LobbyMember.user_id == str(user_id)).all()
    if not memberships:
        return None
    lobby_id = memberships[0].lobby_id
    touched_lobby_ids = {m.lobby_id for m in memberships}
    for m in memberships:
        db.delete(m)
    db.commit()
    for lid in touched_lobby_ids:
        delete_lobby_if_no_members(db, lid)
    return lobby_id


def reset_predictions(db: Session) -> None:
    db.query(PredictionSubmission).filter(PredictionSubmission.status == "pending").update({"status": "canceled", "meta_json": None})
    db.query(PredictionTemplate).update({"is_active": False})
    db.commit()


def reset_lobby_session_state(db: Session) -> None:
    """Hard reset of lobby session data when the last player leaves."""
    lobby = get_or_create_lobby(db)
    lobby.status = "idle"
    lobby.current_video_url = None
    lobby.current_discipline = None
    lobby.active_users_count = 0

    # Session-scoped data that should not leak to the next lobby.
    db.query(PredictionSubmission).delete()
    db.query(PredictionTemplate).delete()
    db.query(ScoreLedger).delete()
    db.query(DetectedEvent).delete()
    db.query(EventDisputeVote).delete()
    db.query(EventDispute).delete()
    db.commit()


def generate_prediction_templates(discipline: str) -> list[tuple[str, str]]:
    cfg = DISCIPLINES.get(discipline)
    if not cfg:
        return []
    return [(item["title"], item["event_type"]) for item in cfg.get("prediction_templates", [])]


def publish_templates(db: Session, discipline: str, lobby_id: str | None = None) -> list[PredictionTemplate]:
    templates = []
    for title, event_type in generate_prediction_templates(discipline):
        item = PredictionTemplate(title=title, event_type=event_type, is_active=True, lobby_id=lobby_id)
        db.add(item)
        templates.append(item)
    db.commit()
    for item in templates:
        db.refresh(item)
    return templates


def available_disciplines() -> list[dict]:
    return [
        {
            "key": key,
            "title": value.get("title", key),
            "markers": value.get("markers", []),
            "event_types": [item["event_type"] for item in value.get("prediction_templates", [])],
        }
        for key, value in DISCIPLINES.items()
    ]


def extract_url_and_headers_for_frame(video_url: str) -> tuple[str | None, dict[str, str]]:
    """
    URL потока + http_headers из yt-dlp для выбранного формата.
    Для Rutube/m3u8 без этих заголовков ffmpeg обычно получает 403.
    """
    opts: dict = {
        "quiet": True,
        "noplaylist": True,
        "skip_download": True,
        "format": "best[height<=720]/best[height<=1080]/best",
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
    except Exception:
        return None, {}
    if not isinstance(info, dict):
        return None, {}
    rf = info.get("requested_formats")
    if isinstance(rf, list):
        for fmt in reversed(rf):
            if isinstance(fmt, dict):
                u = fmt.get("url")
                if isinstance(u, str) and u.startswith("http"):
                    raw = fmt.get("http_headers")
                    hdrs = dict(raw) if isinstance(raw, dict) else {}
                    return u, {str(k): str(v) for k, v in hdrs.items() if v is not None}
    u0 = info.get("url")
    if isinstance(u0, str) and u0.startswith("http"):
        raw = info.get("http_headers")
        hdrs = dict(raw) if isinstance(raw, dict) else {}
        return u0, {str(k): str(v) for k, v in hdrs.items() if v is not None}
    for fmt in reversed(info.get("formats") or []):
        if not isinstance(fmt, dict):
            continue
        u = fmt.get("url")
        if isinstance(u, str) and u.startswith("http"):
            raw = fmt.get("http_headers")
            hdrs = dict(raw) if isinstance(raw, dict) else {}
            return u, {str(k): str(v) for k, v in hdrs.items() if v is not None}
    return None, {}


def extract_stream_url(video_url: str) -> str | None:
    """
    Один HTTP-URL для ffmpeg. Сначала ищем прогрессивный поток (video+audio в одном файле) —
    отдельный DASH video-only URL часто ломает seek через ffmpeg.
    """
    opts: dict = {
        "quiet": True,
        "noplaylist": True,
        "skip_download": True,
        "format": "18/best[acodec!=none][vcodec!=none][height<=720]/best[acodec!=none][vcodec!=none]/best",
    }
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(video_url, download=False)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    direct = info.get("url")
    if isinstance(direct, str) and direct.startswith("http"):
        return direct
    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict):
            continue
        u = fmt.get("url")
        if not isinstance(u, str) or not u.startswith("http"):
            continue
        if fmt.get("vcodec") not in (None, "none") and fmt.get("acodec") not in (None, "none"):
            return u
    for fmt in reversed(info.get("formats") or []):
        if not isinstance(fmt, dict):
            continue
        u = fmt.get("url")
        if isinstance(u, str) and u.startswith("http") and fmt.get("vcodec") not in (None, "none"):
            return u
    for fmt in reversed(info.get("formats") or []):
        u = fmt.get("url") if isinstance(fmt, dict) else None
        if isinstance(u, str) and u.startswith("http"):
            return u
    return None


def _seek_hms(seek_sec: int) -> str:
    t = max(0, int(seek_sec))
    h = t // 3600
    m = (t % 3600) // 60
    s = t % 60
    return f"{h}:{m:02d}:{s:02d}"


def extract_frame_via_ytdlp_section(page_url: str, seek_sec: int) -> tuple[bytes | None, str]:
    """
    Скачивает короткий отрезок через yt-dlp (учитывает DASH/подписи) и берёт первый кадр локально.
    Возвращает (png-bytes | None, stderr/подсказка при ошибке).
    Для Rutube --download-sections часто не поддерживается — см. основной путь с http_headers.
    """
    pl = page_url.lower()
    if "rutube" in pl:
        return None, "rutube: пропуск clip по секциям (нестабильно); используйте кадр через URL+headers"

    start = max(0, int(seek_sec))
    end = start + 10
    section = f"*{_seek_hms(start)}-{_seek_hms(end)}"
    tdir = tempfile.mkdtemp(prefix="aigame-clip-")
    out_tmpl = os.path.join(tdir, "clip.%(ext)s")
    cmd = [
        *ytdlp_argv_prefix(),
        "--no-warnings",
        "-q",
        "-f",
        "best[height<=720]/best[height<=1080]/best",
        "--download-sections",
        section,
        "--force-keyframes-at-cuts",
        "-o",
        out_tmpl,
        page_url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            if not err:
                err = f"yt-dlp exit {proc.returncode} (запуск: {' '.join(cmd[:4])}...)"
            return None, err[:500]
        names = [f for f in os.listdir(tdir) if not f.endswith(".part") and os.path.isfile(os.path.join(tdir, f))]
        if not names:
            return None, "yt-dlp: после скачивания нет файла во временной папке (ffmpeg в PATH?)"
        video_path = os.path.join(tdir, sorted(names)[0])
        ff_snap = _ffmpeg_executable()
        if not ff_snap:
            return None, "ffmpeg не найден в PATH (нужен для кадра из clip)"
        snap = subprocess.run(
            [
                ff_snap,
                "-v",
                "error",
                "-i",
                video_path,
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=60,
        )
        data = snap.stdout if snap.stdout else None
        return (data, "") if data else (None, "ffmpeg: пустой кадр из временного clip")
    except Exception as exc:
        return None, str(exc)[:500]
    finally:
        shutil.rmtree(tdir, ignore_errors=True)


def extract_video_info(video_url: str) -> dict:
    lp = resolve_local_media_file(video_url)
    if lp:
        dur = ffprobe_duration_seconds(lp)
        stem = Path(lp).stem
        return {
            "id": stem,
            "title": f"{stem} dota2 gameplay local",
            "description": "local local_video file",
            "duration": dur,
            "webpage_url": video_url,
        }
    try:
        with YoutubeDL({"quiet": True, "noplaylist": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(video_url, download=False)
            if isinstance(info, dict):
                return info
            return {}
    except Exception:
        return {}


_duration_cache: dict[str, tuple[float | None, float]] = {}


def clear_duration_cache() -> None:
    _duration_cache.clear()


def clear_frame_extract_hint() -> None:
    global _last_frame_extract_hint
    _last_frame_extract_hint = ""


def get_cached_video_duration(page_url: str) -> float | None:
    """Длительность VOD (сек) из yt-dlp; кэш ~3 мин — чтобы clamp seek к реальной длине."""
    now = time_module.monotonic()
    hit = _duration_cache.get(page_url)
    if hit is not None:
        dur, ts = hit
        if now - ts < 180.0:
            return dur
    lp = resolve_local_media_file(page_url)
    if lp:
        dur = ffprobe_duration_seconds(lp)
        _duration_cache[page_url] = (dur, now)
        return dur
    dur: float | None = None
    try:
        with YoutubeDL({"quiet": True, "noplaylist": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(page_url, download=False)
        if isinstance(info, dict):
            raw = info.get("duration")
            if raw is not None:
                dur = float(raw)
    except Exception:
        dur = None
    _duration_cache[page_url] = (dur, now)
    return dur


def extract_first_frame(video_url: str) -> bytes | None:
    return extract_frame_from_page_video(video_url, 5.0)


def extract_frame_from_page_video(page_url: str, seek_seconds: float, vf: str | None = None) -> bytes | None:
    """
    Кадр с позиции seek по страничному URL (как у плеера).
    1) URL + http_headers из yt-dlp (важно для Rutube m3u8).
    2) Прогрессивный URL + общие заголовки.
    3) yt-dlp --download-sections (в основном YouTube; Rutube пропускается).
    """
    global _last_frame_extract_hint
    _last_frame_extract_hint = ""

    duration = get_cached_video_duration(page_url)
    seek = max(0, int(seek_seconds))
    if duration is not None and duration > 0:
        seek = min(seek, max(0, int(duration) - 1))
    else:
        seek = min(seek, 12 * 3600)

    lp = resolve_local_media_file(page_url)
    if lp:
        out = extract_frame_from_local_file(lp, seek, vf=vf)
        if out:
            return out
        return None

    pl = page_url.lower()
    if "youtu.be" in pl or "youtube.com" in pl:
        referer = "https://www.youtube.com/"
    elif "rutube" in pl:
        referer = "https://rutube.ru/"
    else:
        referer = "https://www.google.com/"
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    generic_blob = f"Referer: {referer}\r\nUser-Agent: {ua}\r\n"

    def header_blob_from_format(fmt_hdrs: dict[str, str]) -> str:
        merged: dict[str, str] = {"User-Agent": ua, "Referer": referer}
        for k, v in fmt_hdrs.items():
            if v:
                merged[str(k)] = str(v)
        return "".join(f"{k}: {v}\r\n" for k, v in merged.items())

    def run_ffmpeg_two_passes(header_blob: str, stream: str) -> bytes | None:
        vf_args = [] if not vf else ["-vf", vf]
        attempts: list[list[str]] = [
            [
                "-ss",
                str(seek),
                "-i",
                stream,
                *vf_args,
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ],
        ]
        h, m, s = seek // 3600, (seek % 3600) // 60, seek % 60
        tcode = f"{h:02d}:{m:02d}:{s:02d}"
        attempts.append(
            [
                "-i",
                stream,
                "-ss",
                tcode,
                *vf_args,
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ]
        )
        ff_exe = _ffmpeg_executable()
        if not ff_exe:
            return None
        for args in attempts:
            cmd = [ff_exe, "-v", "error", "-headers", header_blob, *args]
            try:
                proc = subprocess.run(cmd, capture_output=True, check=True, timeout=120)
                if proc.stdout:
                    return proc.stdout
            except Exception:
                continue
        return None

    out: bytes | None = None

    u_fmt, fmt_hdrs = extract_url_and_headers_for_frame(page_url)
    if u_fmt:
        out = run_ffmpeg_two_passes(header_blob_from_format(fmt_hdrs), u_fmt)

    if not out:
        stream_url = extract_stream_url(page_url)
        if stream_url:
            out = run_ffmpeg_two_passes(generic_blob, stream_url)

    if out:
        return out

    clip, clip_err = extract_frame_via_ytdlp_section(page_url, seek)
    if clip:
        return clip

    _last_frame_extract_hint = clip_err or "кадр не получен (ffmpeg/yt-dlp)"
    return None


def classify_frame_with_ollama(frame_bytes: bytes) -> tuple[str, float, str]:
    ollama_model = os.getenv("OLLAMA_VISION_MODEL", "llava")
    candidates = available_disciplines()
    markers = "\n".join(
        f"- {item['key']}: " + ", ".join(item["markers"]) for item in candidates
    )

    prompt = (
        "Ты определяешь дисциплину видео по первому кадру.\n"
        f"Кандидаты: {', '.join(item['key'] for item in candidates)}.\n"
        f"Визуальные маркеры:\n{markers}\n"
        "Верни только JSON формата:\n"
        '{"discipline":"dota2|football|unknown","confidence":0.0,"reason":"..."}\n'
        "Если не уверен, верни unknown."
    )

    parsed, err = call_ollama_vision_json(prompt, frame_bytes, ollama_model, use_format_json=True)
    if parsed is None:
        return "unknown", 0.0, err

    discipline = str(parsed.get("discipline", "unknown"))
    try:
        confidence = float(parsed.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    reason = str(parsed.get("reason", "no reason"))

    if discipline not in DISCIPLINES:
        return "unknown", confidence, reason
    return discipline, confidence, reason


def detect_discipline_from_video(video_url: str) -> tuple[str, float, str]:
    info = extract_video_info(video_url)
    if info:
        text_blob = " ".join(
            [
                str(info.get("title", "")),
                str(info.get("description", "")),
                str(info.get("uploader", "")),
                str(info.get("channel", "")),
                str(info.get("webpage_url", "")),
            ]
        )
        discipline, confidence, reason = detect_discipline_from_text_heuristic(text_blob)
        if discipline != "unknown":
            return discipline, confidence, reason

    frame = extract_first_frame(video_url)
    if frame:
        discipline, confidence, reason = classify_frame_with_ollama(frame)
        if discipline != "unknown":
            return discipline, confidence, reason
    return detect_discipline_from_url_heuristic(video_url)


def _game_clock_prompt_block(discipline: str) -> str:
    if discipline == "dota2":
        return (
            "КРИТИЧНО для Dota 2: в current_state укажи score_radiant, score_dire (убийства с табло) и "
            "game_clock_sec — целое число секунд с ЦЕНТРАЛЬНОГО игрового таймера на HUD "
            "(например 41:25 -> 2485). Это время матча в игре, НЕ время YouTube/Rutube.\n"
            "В каждом элементе changes для событий kill/tower_destroyed добавь тот же game_clock_sec в момент кадра.\n"
            "Не подставляй шаблонные значения: считай числа только с текущего кадра; если не читается, используй -1.\n"
            'Формат JSON: {"current_state":{"score_radiant":-1,"score_dire":-1,"game_clock_sec":-1},'
            '"changes":[{"event_type":"kill","game_clock_sec":-1,"description":"...","confidence":0.9}]}'
        )
    if discipline == "football":
        return (
            "Для футбола: в current_state укажи score_left, score_right и match_clock_sec — секунды с табло матча "
            "(игровое время трансляции, не таймкод видео). В changes для гола укажи match_clock_sec.\n"
            'Пример: {"current_state":{"score_left":1,"score_right":0,"match_clock_sec":1842},'
            '"changes":[{"event_type":"goal","match_clock_sec":1842,"confidence":0.9}]}'
        )
    return "Укажи в current_state игровое время с турнирного табло в секундах, если оно видно."


def _ffmpeg_filter_frame_png(frame_bytes: bytes, vf: str) -> bytes | None:
    ff_exe = _ffmpeg_executable()
    if not ff_exe or not frame_bytes:
        return None
    cmd = [
        ff_exe,
        "-v",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-i",
        "pipe:0",
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=frame_bytes,
            capture_output=True,
            check=True,
            timeout=25,
        )
        return proc.stdout or None
    except Exception:
        return None


def _dota2_hud_crop_variants(frame_bytes: bytes) -> list[bytes]:
    """
    Produce several HUD crops/presets to handle different broadcast overlays.
    """
    variants_vf = [
        # Baseline center-top panel.
        "crop=iw*0.30:ih*0.12:iw*0.35:0,scale=1600:-1:flags=lanczos,eq=contrast=1.35:brightness=0.03:saturation=0.0,unsharp=5:5:1.1:5:5:0.0",
        # Wider area around kills+timer.
        "crop=iw*0.48:ih*0.14:iw*0.26:0,scale=1800:-1:flags=lanczos,eq=contrast=1.40:brightness=0.05:saturation=0.0,unsharp=7:7:1.2:7:7:0.0",
        # Slightly lower crop in case overlay is not at exact top.
        "crop=iw*0.50:ih*0.16:iw*0.25:ih*0.01,scale=1800:-1:flags=lanczos,eq=contrast=1.45:brightness=0.04:saturation=0.0,unsharp=7:7:1.25:7:7:0.0",
        # Full top stripe as fallback.
        "crop=iw:ih*0.18:0:0,scale=2200:-1:flags=lanczos,eq=contrast=1.30:brightness=0.03:saturation=0.0",
    ]
    out: list[bytes] = []
    for vf in variants_vf:
        png = _ffmpeg_filter_frame_png(frame_bytes, vf)
        if png:
            out.append(png)
    return out


def _dota2_state_from_hud_crop(frame_png: bytes, ollama_model: str) -> dict:
    hud_prompt = (
        "Перед тобой только верхний HUD Dota 2 (счёт и таймер). Верни только JSON:\n"
        '{"current_state":{"score_radiant":-1,"score_dire":-1,"game_clock_sec":-1}}\n'
        "Прочитай числа убийств слева/справа и центральный таймер игры MM:SS -> секунды.\n"
        "Если не читается, ставь -1. Ничего не выдумывай."
    )
    hud_parsed, _hud_err = call_ollama_vision_json(
        hud_prompt, frame_png, ollama_model, use_format_json=True
    )
    if not isinstance(hud_parsed, dict):
        return {}
    st = hud_parsed.get("current_state")
    if not isinstance(st, dict):
        return {}
    out: dict[str, int] = {}
    for key in ("score_radiant", "score_dire", "game_clock_sec"):
        val = _safe_int(st.get(key))
        if val is not None:
            out[key] = val
    return out


def _dota2_hud_candidate_quality(state: dict) -> tuple[int, int]:
    """Higher is better: (recognized_fields, plausibility_score)."""
    sr = _safe_int(state.get("score_radiant"))
    sd = _safe_int(state.get("score_dire"))
    gc = _safe_int(state.get("game_clock_sec"))
    recognized = 0
    plaus = 0
    if sr is not None and sr >= 0:
        recognized += 1
        if sr <= 150:
            plaus += 1
    if sd is not None and sd >= 0:
        recognized += 1
        if sd <= 150:
            plaus += 1
    if gc is not None and gc >= 0:
        recognized += 1
        if 60 <= gc <= DOTA2_MAX_CLOCK_SEC:
            plaus += 2
    if sr == 0 and sd == 0 and gc == 750:
        plaus -= 3
    return recognized, plaus


def _merge_dota2_hud_from_variants(
    current_state: dict, frame_bytes: bytes, ollama_model: str, previous_state: dict
) -> dict:
    merged = dict(current_state)
    best = dict(current_state)
    best_quality = _dota2_hud_candidate_quality(best)
    for crop in _dota2_hud_crop_variants(frame_bytes):
        cand = _dota2_state_from_hud_crop(crop, ollama_model)
        if not cand:
            continue
        quality = _dota2_hud_candidate_quality(cand)
        if quality > best_quality:
            best_quality = quality
            best = cand
    for key in ("score_radiant", "score_dire", "game_clock_sec"):
        v_best = _safe_int(best.get(key))
        if v_best is not None and v_best >= 0:
            merged[key] = v_best
            continue
        v_cur = _safe_int(merged.get(key))
        if v_cur is None:
            merged[key] = -1
    # Deterministic OCR fallback for tiny HUD fonts (works without LLM hallucinations).
    if _dota2_state_needs_hud_retry(merged):
        ocr_state = _dota2_state_from_rapidocr(frame_bytes)
        for key in ("score_radiant", "score_dire", "game_clock_sec"):
            v = _safe_int(ocr_state.get(key))
            if v is not None and v >= 0:
                merged[key] = v
    # Side-specific OCR for kill counters (left/right numbers near the center timer).
    for side, key in (("left", "score_radiant"), ("right", "score_dire")):
        if _safe_int(merged.get(key)) is None or _safe_int(merged.get(key)) < 0:
            sv = _dota2_side_kills_from_rapidocr(frame_bytes, side=side)
            if sv is not None:
                merged[key] = sv
    # Dota2 match timer:
    # - `auto` (default): use classifier only when template preload is ready.
    # - `1/true/yes`: force classifier.
    # - `0/false/no`: disable classifier.
    cls_mode = os.getenv("AI_GAME_DOTA2_TIMER_CLASSIFIER", "auto").strip().lower()
    if cls_mode in ("1", "true", "yes"):
        use_classifier = True
    elif cls_mode in ("0", "false", "no"):
        use_classifier = False
    else:
        use_classifier = _timer_templates_preloaded or _timer_templates_ready
    if use_classifier:
        t_timer = _dota2_timer_from_digit_classifier(frame_bytes, ollama_model)
        if t_timer is not None:
            merged["game_clock_sec"] = t_timer
    merged = _stabilize_dota2_hud_state(merged, previous_state)
    return merged


def _dota2_state_needs_hud_retry(state: dict) -> bool:
    sr = _safe_int(state.get("score_radiant"))
    sd = _safe_int(state.get("score_dire"))
    gc = _safe_int(state.get("game_clock_sec"))
    if sr is None or sd is None or gc is None:
        return True
    if sr < 0 or sd < 0 or gc < 0:
        return True
    # Common template echo.
    if sr == 0 and sd == 0 and gc == 750:
        return True
    return False


def _dota2_state_from_cv_only(frame_bytes: bytes, previous_state: dict, ollama_model: str) -> dict:
    """
    Fast CV-only Dota2 HUD extraction (no Ollama calls).
    """
    state = dict(previous_state or {})

    # Broad OCR pass for timer + rough kills.
    ocr_state = _dota2_state_from_rapidocr(frame_bytes)
    for key in ("score_radiant", "score_dire", "game_clock_sec"):
        v = _safe_int(ocr_state.get(key))
        if v is not None and v >= 0:
            state[key] = v

    # Side-specific kills OCR is usually better than broad pass.
    left = _dota2_side_kills_from_rapidocr(frame_bytes, side="left")
    if left is not None and 0 <= left <= 150:
        state["score_radiant"] = int(left)
    right = _dota2_side_kills_from_rapidocr(frame_bytes, side="right")
    if right is not None and 0 <= right <= 150:
        state["score_dire"] = int(right)

    # Timer from CV templates first; fallback to center rapidocr.
    timer: int | None = None
    extracted = _timer_extract_digit_images(frame_bytes)
    if extracted is not None:
        digit_imgs, left_digit_count = extracted
        timer = _timer_classify_from_templates(digit_imgs)
        if timer is None and not _timer_templates_preloaded:
            t_trusted = _dota2_timer_from_center_rapidocr(frame_bytes)
            if t_trusted is not None and 60 <= t_trusted <= DOTA2_MAX_CLOCK_SEC:
                _timer_bootstrap_digit_templates(digit_imgs, left_digit_count, t_trusted)
                timer = t_trusted
    if timer is None:
        timer = _dota2_timer_from_center_rapidocr(frame_bytes)
    # Correct common OCR/CV omission of tens-of-minutes digit:
    # 13:04 -> 3:04, 26:31 -> 6:31, etc.
    prev_t = _safe_int((previous_state or {}).get("game_clock_sec"))
    if (
        timer is not None
        and prev_t is not None
        and prev_t >= 600
        and timer < prev_t - 300
        and timer < 600
    ):
        best = int(timer)
        cand = int(timer)
        while cand + 600 <= DOTA2_MAX_CLOCK_SEC:
            cand += 600
            if abs(cand - prev_t) < abs(best - prev_t):
                best = cand
        timer = best
    if timer is not None and 0 <= timer <= DOTA2_MAX_CLOCK_SEC:
        state["game_clock_sec"] = int(timer)

    # Guard impossible values.
    gc = _safe_int(state.get("game_clock_sec"))
    if gc is not None and not (0 <= gc <= DOTA2_MAX_CLOCK_SEC):
        state["game_clock_sec"] = -1
    sr = _safe_int(state.get("score_radiant"))
    sd = _safe_int(state.get("score_dire"))
    if sr is not None and not (0 <= sr <= 150):
        state["score_radiant"] = -1
    if sd is not None and not (0 <= sd <= 150):
        state["score_dire"] = -1

    return _stabilize_dota2_hud_state(state, previous_state)


def _dota2_kill_changes_from_score_delta(previous_state: dict, current_state: dict) -> list[dict]:
    """
    CV-only event synthesis for Dota2:
    if kill counters increased, emit one or more `kill` events.
    """
    prev_r = _safe_int(previous_state.get("score_radiant"))
    prev_d = _safe_int(previous_state.get("score_dire"))
    curr_r = _safe_int(current_state.get("score_radiant"))
    curr_d = _safe_int(current_state.get("score_dire"))
    gc = _safe_int(current_state.get("game_clock_sec"))
    if gc is None or gc < 0:
        gc = -1

    if prev_r is None or prev_r < 0:
        prev_r = curr_r if curr_r is not None and curr_r >= 0 else 0
    if prev_d is None or prev_d < 0:
        prev_d = curr_d if curr_d is not None and curr_d >= 0 else 0
    if curr_r is None or curr_r < 0:
        curr_r = prev_r
    if curr_d is None or curr_d < 0:
        curr_d = prev_d

    dr = max(0, int(curr_r) - int(prev_r))
    dd = max(0, int(curr_d) - int(prev_d))
    total = dr + dd
    if total <= 0:
        return []
    # Cap bursts to avoid flooding on OCR jumps.
    total = min(total, 3)
    return [
        {
            "event_type": "kill",
            "confidence": 0.92,
            "description": "cv_score_delta",
            "game_clock_sec": int(gc),
        }
        for _ in range(total)
    ]


def _parse_mmss_from_ocr_text(text: str) -> int | None:
    """
    OCR output can miss/replace ':'.
    Try several patterns to recover MM:SS -> seconds.
    """
    if not isinstance(text, str):
        return None
    s = text.strip().replace("O", "0").replace("o", "0")
    s = s.replace("：", ":").replace("–", ":").replace("-", ":").replace("—", ":")
    # 1) with colon
    m = re.search(r"(\d{1,2})\s*:\s*(\d{1,2})", s)
    if m:
        mm = int(m.group(1))
        ss = int(m.group(2))
        if 0 <= mm <= 99 and 0 <= ss < 60:
            return mm * 60 + ss
    # 2) with space between groups, seconds often two digits
    m = re.search(r"(\d{1,2})\s+(\d{2})", s)
    if m:
        mm = int(m.group(1))
        ss = int(m.group(2))
        if 0 <= mm <= 99 and 0 <= ss < 60:
            return mm * 60 + ss
    # 3) digits-only fallback: 3 digits -> MSS, 4 digits -> MMSS
    digits = re.sub(r"\D", "", s)
    if len(digits) == 3:
        mm = int(digits[0])
        ss = int(digits[1:])
        if 0 <= mm <= 99 and 0 <= ss < 60:
            return mm * 60 + ss
    if len(digits) == 4:
        mm = int(digits[:2])
        ss = int(digits[2:])
        if 0 <= mm <= 99 and 0 <= ss < 60:
            return mm * 60 + ss
    return None


def _dota2_side_kills_from_rapidocr(frame_bytes: bytes, *, side: str) -> int | None:
    ocr = _rapidocr_instance()
    if not ocr or not frame_bytes:
        return None
    try:
        import cv2
        import numpy as np
    except Exception:
        return None
    # Focused boxes for left/right kill counters around center HUD.
    if side == "left":
        vf = "crop=iw*0.08:ih*0.08:iw*0.405:ih*0.01,scale=1800:-1:flags=lanczos,eq=contrast=1.55:brightness=0.06:saturation=0.0,unsharp=7:7:1.4:7:7:0.0"
    else:
        vf = "crop=iw*0.08:ih*0.08:iw*0.515:ih*0.01,scale=1800:-1:flags=lanczos,eq=contrast=1.55:brightness=0.06:saturation=0.0,unsharp=7:7:1.4:7:7:0.0"
    png = _ffmpeg_filter_frame_png(frame_bytes, vf)
    if not png:
        return None
    img = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    thr = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
    )
    res, _elapsed = ocr(thr)
    if not res:
        return None
    best: tuple[float, int] | None = None
    for item in res:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        txt = str(item[1]).strip().replace("O", "0")
        try:
            conf = float(item[2])
        except Exception:
            conf = 0.0
        if conf < 0.40:
            continue
        if re.fullmatch(r"\d{1,3}", txt):
            v = int(txt)
            if 0 <= v <= 150:
                score = conf
                if best is None or score > best[0]:
                    best = (score, v)
    return best[1] if best else None


def _stabilize_dota2_hud_state(current_state: dict, previous_state: dict) -> dict:
    out = dict(current_state)
    prev = previous_state or {}
    curr_t = _safe_int(out.get("game_clock_sec"))
    prev_t = _safe_int(prev.get("game_clock_sec"))
    curr_r = _safe_int(out.get("score_radiant"))
    curr_d = _safe_int(out.get("score_dire"))
    total_kills = (curr_r or 0) + (curr_d or 0)
    # Timer stabilization: drop impossible jumps (e.g. 45:xx <-> 2:10).
    if prev_t is not None and prev_t >= 0:
        if curr_t is None or curr_t < 0:
            out["game_clock_sec"] = prev_t
        elif curr_t < 600 and prev_t > 1200:
            out["game_clock_sec"] = prev_t
        elif abs(curr_t - prev_t) > 45:
            out["game_clock_sec"] = prev_t
    # Plausibility guard for late game: high total kills rarely match very early clock.
    if curr_t is not None and curr_t >= 0:
        if total_kills >= 18 and curr_t < 600:
            if prev_t is not None and prev_t >= 0:
                out["game_clock_sec"] = prev_t
            else:
                out["game_clock_sec"] = -1
    # Score stabilization: keep previous known score if unreadable now.
    for k in ("score_radiant", "score_dire"):
        cv = _safe_int(out.get(k))
        pv = _safe_int(prev.get(k))
        if pv is not None and pv >= 0:
            if cv is None or cv < 0:
                out[k] = pv
            elif abs(cv - pv) > 3:
                out[k] = pv
    return out


def _rapidocr_instance():
    global _rapidocr_engine
    if _rapidocr_engine is not None:
        return _rapidocr_engine
    try:
        from rapidocr_onnxruntime import RapidOCR

        _rapidocr_engine = RapidOCR()
    except Exception:
        _rapidocr_engine = False
    return _rapidocr_engine


def _box_center(box: list[list[float]] | list[tuple[float, float]]) -> tuple[float, float]:
    if not box:
        return 0.0, 0.0
    x = sum(float(p[0]) for p in box) / len(box)
    y = sum(float(p[1]) for p in box) / len(box)
    return x, y


def _dota2_state_from_rapidocr(frame_bytes: bytes) -> dict:
    ocr = _rapidocr_instance()
    if not ocr or not frame_bytes:
        return {}
    try:
        import cv2
        import numpy as np
    except Exception:
        return {}

    # Wider center-top crop that usually contains kills + match timer.
    vf = (
        "crop=iw*0.45:ih*0.16:iw*0.275:0,"
        "scale=3000:-1:flags=lanczos,"
        "eq=contrast=1.45:brightness=0.05:saturation=0.0,"
        "unsharp=7:7:1.3:7:7:0.0"
    )
    png = _ffmpeg_filter_frame_png(frame_bytes, vf)
    if not png:
        return {}
    img = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return {}
    res, _elapsed = ocr(img)
    # Some HUD overlays (grey/low-contrast) OCR better with inverted thresholding.
    if not res:
        gray2 = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        thr2 = cv2.adaptiveThreshold(
            gray2, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
        )
        thr2_inv = 255 - thr2
        res, _ = ocr(thr2)
        if not res:
            res, _ = ocr(thr2_inv)
    if not res:
        return {}

    h, w = img.shape[:2]
    center_x = w / 2.0
    timer_sec: int | None = None
    left_candidates: list[tuple[float, int]] = []
    right_candidates: list[tuple[float, int]] = []

    for item in res:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        box, raw_text, raw_conf = item[0], str(item[1]), item[2]
        try:
            conf = float(raw_conf)
        except Exception:
            conf = 0.0
        txt = raw_text.strip().replace("O", "0")
        # Timer candidate MM:SS (robust parser)
        t = _parse_mmss_from_ocr_text(txt)
        if t is not None and 60 <= t <= DOTA2_MAX_CLOCK_SEC and (timer_sec is None or conf > 0.65):
            timer_sec = t
        # Kill candidate integer
        if conf < 0.45:
            continue
        if re.fullmatch(r"\d{1,3}", txt):
            v = int(txt)
            if 0 <= v <= 150:
                x, y = _box_center(box)
                # Keep candidates around lower part of this crop (where kills usually appear).
                if y >= h * 0.40:
                    score = conf - abs(x - center_x) / max(1.0, center_x)
                    if x < center_x:
                        left_candidates.append((score, v))
                    else:
                        right_candidates.append((score, v))

    out: dict[str, int] = {}
    if timer_sec is not None:
        out["game_clock_sec"] = timer_sec
    if left_candidates:
        out["score_radiant"] = max(left_candidates, key=lambda t: t[0])[1]
    if right_candidates:
        out["score_dire"] = max(right_candidates, key=lambda t: t[0])[1]
    return out


def _dota2_timer_from_center_rapidocr(frame_bytes: bytes) -> int | None:
    """
    Read ONLY the center-top timer region to avoid false MM:SS from other HUD areas.
    """
    ocr = _rapidocr_instance()
    if not ocr or not frame_bytes:
        return None
    try:
        import cv2
        import numpy as np
    except Exception:
        return None
    # Ensemble of timer ROI crops because broadcast overlay shifts in 4K vs 1080p.
    vfs = [
        # Top center stripe.
        "crop=iw*0.42:ih*0.14:iw*0.29:0,scale=3000:-1:flags=lanczos,eq=contrast=1.55:brightness=0.06:saturation=0.0,unsharp=7:7:1.4:7:7:0.0",
        # Slightly wider / taller to catch digits that shift down.
        "crop=iw*0.52:ih*0.18:iw*0.24:0,scale=3000:-1:flags=lanczos,eq=contrast=1.60:brightness=0.07:saturation=0.0,unsharp=8:8:1.5:8:8:0.0",
    ]

    best_any: tuple[float, int] | None = None
    best_late: tuple[float, int] | None = None
    for vf in vfs:
        png = _ffmpeg_filter_frame_png(frame_bytes, vf)
        if not png:
            continue
        img = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        thr = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
        )
        res, _elapsed = ocr(thr)
        if not res:
            res, _elapsed = ocr(255 - thr)
        if not res:
            continue

        h, w = thr.shape[:2]
        cx = w / 2.0
        for item in res:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            box, raw_text, raw_conf = item[0], str(item[1]), item[2]
            try:
                conf = float(raw_conf)
            except Exception:
                conf = 0.0
            txt = raw_text.strip().replace("O", "0")
            t = _parse_mmss_from_ocr_text(txt)
            if t is None or not (60 <= t <= DOTA2_MAX_CLOCK_SEC):
                continue
            x, y = _box_center(box)
            score = conf - (abs(x - cx) / max(1.0, cx)) - (0.4 if y > h * 0.65 else 0.0)
            if best_any is None or score > best_any[0]:
                best_any = (score, t)
            if t >= 600:
                late_score = score + 0.25
                if best_late is None or late_score > best_late[0]:
                    best_late = (late_score, t)
    if best_late:
        return best_late[1]
    return best_any[1] if best_any else None


def _dota2_timer_from_ollama_crop(frame_bytes: bytes, ollama_model: str) -> int | None:
    """
    Read ONLY the Dota2 match timer (MM:SS) from a strict crop.
    Returns seconds or None.
    """
    try:
        import cv2
        import numpy as np
    except Exception:
        return None

    # Crop in Python to avoid ffmpeg-vf failures on some PNGs.
    img = cv2.imdecode(np.frombuffer(frame_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None

    h0, w0 = img.shape[:2]
    x0 = int(w0 * 0.20)
    y0 = int(h0 * 0.00)
    ww = int(w0 * 0.60)
    hh = int(h0 * 0.28)
    x0 = max(0, min(x0, w0 - 1))
    y0 = max(0, min(y0, h0 - 1))
    ww = max(1, min(ww, w0 - x0))
    hh = max(1, min(hh, h0 - y0))
    roi = img[y0 : y0 + hh, x0 : x0 + ww]

    target_w = 3200
    scale = target_w / max(1, roi.shape[1])
    roi = cv2.resize(roi, (target_w, int(roi.shape[0] * scale)), interpolation=cv2.INTER_LANCZOS4)

    # Contrast enhance to make digits readable for the vision model.
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray = clahe.apply(gray)
    blur = cv2.GaussianBlur(gray, (0, 0), 1.2)
    sharp = cv2.addWeighted(gray, 1.6, blur, -0.6, 0)
    roi_bgr = cv2.cvtColor(sharp, cv2.COLOR_GRAY2BGR)

    ok, buf = cv2.imencode(".png", roi_bgr)
    if not ok:
        return None
    png = buf.tobytes()
    prompt = (
        "Перед тобой только верхний таймер матча Dota 2 в формате MM:SS (например 19:27). "
        "Никаких других таймеров/чисел. Прочитай MM:SS и верни только JSON: "
        "{\"game_clock_sec\": <секунды>}. Если прочитать нельзя, поставь -1."
    )
    parsed, _err = call_ollama_vision_json(prompt, png, ollama_model, use_format_json=True)
    if not isinstance(parsed, dict):
        return None
    val = _safe_int(parsed.get("game_clock_sec"))
    if val is None or val < 0:
        return None
    return val


def _timer_extract_digit_images(frame_bytes: bytes) -> tuple[list, int] | None:
    """
    Extract digit bitmaps from a fixed timer ROI (4 digits when minutes show as MM:SS,
    or 3 digits when minutes is single-digit).

    Returns: (digit_images, left_digit_count)
    """
    if not frame_bytes:
        return None
    try:
        import cv2
        import numpy as np
    except Exception:
        return None

    # Decode full frame and crop center-top timer ROI.
    # We use a small cascade of centered ROIs (different widths/heights)
    # to handle overlay shifts without including score counters.
    img = cv2.imdecode(np.frombuffer(frame_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None

    h0, w0 = img.shape[:2]
    roi_variants = [
        (0.44, 0.00, 0.12, 0.14),
        (0.42, 0.00, 0.16, 0.16),
        (0.40, 0.00, 0.20, 0.18),
    ]

    def _extract_from_roi(roi_img) -> tuple[list, int] | None:
        target_w = 1800
        scale = target_w / max(1, roi_img.shape[1])
        roi_img = cv2.resize(
            roi_img, (target_w, int(roi_img.shape[0] * scale)), interpolation=cv2.INTER_LANCZOS4
        )
        gray = cv2.cvtColor(roi_img, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        thr = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
        )
        thr_variants = (thr, 255 - thr)
        h, w = gray.shape[:2]

        def _pick_boxes(binary: "np.ndarray") -> list[tuple[int, int, int, int]]:
            res_boxes = []
            cnts, _hier = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for c in cnts:
                x, y, bw, bh = cv2.boundingRect(c)
                if bh < int(0.22 * h):
                    continue
                if bw < int(0.015 * w) or bw > int(0.30 * w):
                    continue
                area = bw * bh
                if area < int(0.0007 * w * h):
                    continue
                if y > int(0.85 * h):
                    continue
                res_boxes.append((x, y, bw, bh))
            if not res_boxes:
                return []
            # Keep center-near boxes to avoid score counters when ROI is wider.
            cx = w / 2.0
            res_boxes.sort(key=lambda b: (abs((b[0] + b[2] / 2.0) - cx), -(b[2] * b[3])))
            trimmed = res_boxes[:6]
            trimmed.sort(key=lambda b: b[0])
            # Prefer contiguous sequence of 3-4 boxes.
            if len(trimmed) >= 4:
                # best 4 by area but preserving x order
                best4 = sorted(trimmed, key=lambda b: b[2] * b[3], reverse=True)[:4]
                best4.sort(key=lambda b: b[0])
                return best4
            return trimmed

        for timg in thr_variants:
            candidates = _pick_boxes(timg)
            if len(candidates) not in (3, 4):
                continue
            left_digit_count = 1 if len(candidates) == 3 else 2
            digit_imgs: list = []
            for x, y, bw, bh in candidates:
                patch = gray[max(0, y - 2) : min(h, y + bh + 2), max(0, x - 2) : min(w, x + bw + 2)]
                if patch.size == 0:
                    continue
                patch = cv2.resize(patch, (28, 28), interpolation=cv2.INTER_LANCZOS4)
                patch_f = patch.astype("float32") / 255.0
                if patch_f.mean() > 0.55:
                    patch_f = 1.0 - patch_f
                digit_imgs.append(patch_f)
            if len(digit_imgs) == len(candidates):
                return digit_imgs, left_digit_count
        return None

    for rx, ry, rw, rh in roi_variants:
        x0 = int(w0 * rx)
        y0 = int(h0 * ry)
        ww = int(w0 * rw)
        hh = int(h0 * rh)
        x0 = max(0, min(x0, w0 - 1))
        y0 = max(0, min(y0, h0 - 1))
        ww = max(1, min(ww, w0 - x0))
        hh = max(1, min(hh, h0 - y0))
        roi = img[y0 : y0 + hh, x0 : x0 + ww]
        got = _extract_from_roi(roi)
        if got is not None:
            return got
    return None


def _timer_digit_cosine_similarity(a, b) -> float:
    import numpy as np

    a1 = a.reshape(-1).astype("float32")
    b1 = b.reshape(-1).astype("float32")
    denom = (np.linalg.norm(a1) * np.linalg.norm(b1)) + 1e-8
    return float(np.dot(a1, b1) / denom)


def _timer_bootstrap_digit_templates(digit_imgs: list, left_digit_count: int, timer_sec: int) -> None:
    global _timer_templates_ready, _timer_digit_templates
    if timer_sec < 60 or timer_sec > DOTA2_MAX_CLOCK_SEC:
        return
    mm = timer_sec // 60
    ss = timer_sec % 60
    # Extract visible digits mapping by left_digit_count.
    if left_digit_count == 2:
        digits = [mm // 10, mm % 10, ss // 10, ss % 10]
    else:
        # single-digit minutes => visible digits: [min_ones, sec_tens, sec_ones]
        digits = [mm % 10, ss // 10, ss % 10]

    if len(digit_imgs) != len(digits):
        return

    for dval, din_img in zip(digits, digit_imgs):
        if 0 <= dval <= 9:
            templ_list = _timer_digit_templates.setdefault(dval, [])
            if len(templ_list) < _TIMER_TEMPLATE_MAX_PER_DIGIT:
                templ_list.append(din_img)

    # Recompute readiness.
    enough = sum(1 for i in range(10) if len(_timer_digit_templates.get(i, [])) >= _TIMER_TEMPLATE_MIN_PER_DIGIT)
    _timer_templates_ready = enough >= 8


def _parse_learning_expected_times(readme_text: str) -> dict[int, int]:
    out: dict[int, int] = {}
    if not isinstance(readme_text, str) or not readme_text.strip():
        return out
    pat = re.compile(r"- screenshot (\d+)\{(?P<body>.*?)\n\}", re.S)
    for m in pat.finditer(readme_text):
        idx = int(m.group(1))
        body = m.group("body")
        tm = re.search(r"expected time:\s*([0-9]{1,2}):([0-9]{2})", body)
        if not tm:
            continue
        mm = int(tm.group(1))
        ss = int(tm.group(2))
        out[idx] = mm * 60 + ss
    return out


def preload_timer_templates_from_learning() -> dict[str, int | bool]:
    """
    Bootstrap timer digit templates from local learning screenshots.
    This is CV-only and avoids depending on OCR/LLM for initial labels.
    """
    global _timer_templates_ready, _timer_templates_preloaded
    enabled = os.getenv("AI_GAME_DOTA2_TIMER_PRELOAD", "1").strip().lower() not in ("0", "false", "no")
    if not enabled:
        return {"enabled": False, "loaded_shots": 0, "digit_coverage": 0, "preloaded": False}

    root = project_root() / "learning"
    readme = root / "README.md"
    shots_dir = root / "screenshots"
    if not readme.is_file() or not shots_dir.is_dir():
        return {"enabled": True, "loaded_shots": 0, "digit_coverage": 0, "preloaded": False}

    try:
        expected = _parse_learning_expected_times(readme.read_text(encoding="utf-8"))
    except Exception:
        expected = {}
    if not expected:
        return {"enabled": True, "loaded_shots": 0, "digit_coverage": 0, "preloaded": False}

    loaded = 0
    for idx, timer_sec in sorted(expected.items()):
        p = shots_dir / f"{idx}.png"
        if not p.is_file():
            continue
        try:
            frame_bytes = p.read_bytes()
        except Exception:
            continue
        extracted = _timer_extract_digit_images(frame_bytes)
        if extracted is None:
            continue
        digit_imgs, left_digit_count = extracted
        _timer_bootstrap_digit_templates(digit_imgs, left_digit_count, int(timer_sec))
        loaded += 1

    digit_coverage = sum(1 for i in range(10) if len(_timer_digit_templates.get(i, [])) > 0)
    # For this project, learning set is trusted and validated manually;
    # allow classifier when we have broad enough digit coverage.
    if loaded >= 5 and digit_coverage >= 6:
        _timer_templates_ready = True
        _timer_templates_preloaded = True
    return {
        "enabled": True,
        "loaded_shots": loaded,
        "digit_coverage": digit_coverage,
        "preloaded": _timer_templates_preloaded,
    }


def _timer_classify_from_templates(digit_imgs: list) -> int | None:
    """
    Returns timer seconds from digit images, or None if templates are not sufficient.
    """
    # If we don't have enough templates, don't guess.
    if not _timer_templates_ready:
        return None
    if not digit_imgs:
        return None

    # Classify each digit independently by best cosine similarity.
    classified_digits: list[int] = []
    for din in digit_imgs:
        best_d = None
        best_sim = -1.0
        for dval, templ_list in _timer_digit_templates.items():
            if not templ_list:
                continue
            for templ in templ_list:
                sim = _timer_digit_cosine_similarity(din, templ)
                if sim > best_sim:
                    best_sim = sim
                    best_d = dval
        # Similarity threshold to avoid random guesses.
        if best_d is None or best_sim < 0.20:
            return None
        classified_digits.append(int(best_d))

    if len(digit_imgs) == 4:
        mm = classified_digits[0] * 10 + classified_digits[1]
        ss = classified_digits[2] * 10 + classified_digits[3]
    elif len(digit_imgs) == 3:
        mm = classified_digits[0]
        ss = classified_digits[1] * 10 + classified_digits[2]
    else:
        return None

    timer_sec = mm * 60 + ss
    if 60 <= timer_sec <= DOTA2_MAX_CLOCK_SEC:
        return timer_sec
    return None


def _dota2_timer_from_digit_classifier(frame_bytes: bytes, ollama_model: str) -> int | None:
    """
    CV-first timer:
    1) Extract digits and classify using stored templates (if ready).
    2) If not ready, bootstrap templates using RapidOCR/Ollama trusted MM:SS.
    """
    global _last_timer_template_ollama_collect

    if not frame_bytes:
        return None

    extracted = _timer_extract_digit_images(frame_bytes)
    if extracted is not None:
        digit_imgs, left_digit_count = extracted
        # If templates ready, prefer CV classification.
        t_cv = _timer_classify_from_templates(digit_imgs)
        if t_cv is not None:
            return t_cv

        # When templates are preloaded from trusted learning data,
        # do not poison templates with potentially wrong OCR.
        if _timer_templates_preloaded:
            return None

        # Bootstrap templates only from local OCR signal (no extra LLM calls here;
        # otherwise fallback path can hang on repeated timeouts).
        t_trusted = _dota2_timer_from_center_rapidocr(frame_bytes)
        if t_trusted is not None and t_trusted >= 60:
            _timer_bootstrap_digit_templates(digit_imgs, left_digit_count, t_trusted)
            return int(t_trusted)
        return None

    # If we couldn't extract digits, fall back to OCR/LLM.
    t_center = _dota2_timer_from_center_rapidocr(frame_bytes)
    if t_center is not None:
        return t_center
    try:
        return _dota2_timer_from_ollama_crop(frame_bytes, ollama_model)
    except Exception:
        return None


def _dota2_digits_from_ollama_digit_patches(digit_imgs: list, ollama_model: str) -> list[int] | None:
    """
    Ask Ollama to classify each digit patch independently.
    Returns digit list (len == 3 or 4) with values 0..9.
    """
    try:
        import cv2
        import numpy as np
    except Exception:
        return None

    if not digit_imgs:
        return None
    out: list[int] = []
    for din in digit_imgs:
        din_arr = din
        if not hasattr(din_arr, "shape"):
            return None
        # din is 28x28 float 0..1. Convert to uint8 grayscale.
        img8 = (np.clip(din_arr, 0.0, 1.0) * 255.0).astype("uint8")
        # If digit is too dark, invert.
        if img8.mean() > 180:
            img8 = 255 - img8
        ok, buf = cv2.imencode(".png", img8)
        if not ok:
            return None
        png = buf.tobytes()

        prompt = (
            "Это изображение содержит ОДНУ цифру (0-9) из таймера Dota 2. "
            "Верни только JSON вида {\"digit\": <0..9>}. Никаких других слов."
        )
        parsed, err = call_ollama_vision_json(prompt, png, ollama_model, use_format_json=True)
        if not isinstance(parsed, dict):
            return None
        dval = _safe_int(parsed.get("digit"))
        if dval is None or not (0 <= dval <= 9):
            return None
        out.append(int(dval))
    return out


def parse_clock_mm_ss(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().replace("–", "-")
    m = re.match(r"^\s*(\d+):([0-5]\d)\s*$", normalized)
    if not m:
        return None
    minutes = int(m.group(1))
    seconds = int(m.group(2))
    if minutes > 999:
        return None
    return minutes * 60 + seconds


def _vod_seek_seconds_from_state(state: dict | None) -> int:
    """Playback position on the VOD timeline (same basis as PredictionSubmission.eta_seconds)."""
    if not isinstance(state, dict):
        return 0
    for key in ("_current_playback_seek_sec", "_playback_seek_sec"):
        v = _safe_int(state.get(key))
        if v is not None and v >= 0:
            return int(v)
    return 0


def game_clock_seconds_from_state(discipline: str, state: dict) -> int | None:
    if not isinstance(state, dict):
        return None
    if discipline == "dota2":
        for key in ("game_clock_sec", "game_time_sec"):
            v = _safe_int(state.get(key))
            if v is not None and 0 <= v <= DOTA2_MAX_CLOCK_SEC:
                return v
        p = parse_clock_mm_ss(state.get("game_clock_text") or state.get("game_time_text"))
        if p is not None and 0 <= p <= DOTA2_MAX_CLOCK_SEC:
            return p
    if discipline == "football":
        for key in ("match_clock_sec", "clock_sec", "game_clock_sec"):
            v = _safe_int(state.get(key))
            if v is not None and v >= 0:
                return v
        p = parse_clock_mm_ss(state.get("match_clock_text") or state.get("clock_text"))
        if p is not None:
            return p
    return None


def scoring_seconds_for_change(
    discipline: str,
    current_state: dict,
    raw: dict,
    raw_model_video_time: int,
) -> int:
    """
    Seconds on the in-game / broadcast match clock used for prediction scoring.
    Prefer HUD values from current_state, then from the change object; avoid raw wall time.
    """
    g = game_clock_seconds_from_state(discipline, current_state)
    if g is not None:
        return g
    if discipline == "dota2":
        for key in ("game_clock_sec", "game_time_sec"):
            v = _safe_int(raw.get(key))
            if v is not None and v >= 0:
                return v
        p = parse_clock_mm_ss(raw.get("game_clock_text") or raw.get("game_time_text"))
        if p is not None:
            return p
    if discipline == "football":
        for key in ("match_clock_sec", "clock_sec", "game_clock_sec"):
            v = _safe_int(raw.get(key))
            if v is not None and v >= 0:
                return v
        p = parse_clock_mm_ss(raw.get("match_clock_text") or raw.get("clock_text"))
        if p is not None:
            return p
    v = _safe_int(raw.get("video_time_sec"))
    if v is not None and v >= 0:
        return v
    return max(0, raw_model_video_time)


def detect_events_from_frame_with_ollama(
    frame_bytes: bytes, discipline: str, previous_state: dict | None = None
) -> tuple[dict, list[dict], str]:
    previous_state = previous_state or {}
    if discipline == "dota2":
        # Dota2 path is OpenCV-only: no Ollama in hot loop.
        reader = get_dota2_hud_reader()
        frame = reader.decode_frame(frame_bytes)
        if frame is not None:
            hud = reader.read_hud(frame, previous_state=previous_state)
            cv_state = hud.to_dict()
            changes = _dota2_kill_changes_from_score_delta(previous_state, cv_state)
            return cv_state, changes, "ok"
        # Fallback for unreadable frame bytes.
        return previous_state, [], "cv_decode_failed"

    ollama_model = os.getenv("OLLAMA_VISION_MODEL", "llava")
    markers = DISCIPLINES.get(discipline, {}).get("markers", [])
    event_types = [item["event_type"] for item in DISCIPLINES.get(discipline, {}).get("prediction_templates", [])]
    clock_help = _game_clock_prompt_block(discipline)

    prompt = (
        "Ты анализируешь кадр видео и ищешь изменения состояния.\n"
        f"Дисциплина: {discipline}\n"
        f"Визуальные маркеры: {', '.join(markers)}\n"
        f"Типы событий: {', '.join(event_types)}\n"
        f"{clock_help}\n"
        f"Предыдущее состояние: {json.dumps(previous_state, ensure_ascii=False)}\n"
        "Верни только JSON: объект с полями current_state и changes (массив). "
        "Каждый change: event_type, confidence, description; для момента времени используй game_clock_sec или "
        "match_clock_sec как указано выше (не выдумывай позицию на шкале видеоплеера).\n"
        "Если изменений нет, верни пустой массив changes."
    )

    parsed, err = call_ollama_vision_json(prompt, frame_bytes, ollama_model, use_format_json=True)
    if parsed is None:
        # Keep HUD ticking even when LLM times out: use local CV extraction for Dota2 state.
        if discipline == "dota2":
            cv_state = _merge_dota2_hud_from_variants(
                current_state=previous_state,
                frame_bytes=frame_bytes,
                ollama_model=ollama_model,
                previous_state=previous_state,
            )
            return cv_state, [], err
        return previous_state, [], err

    current_state = parsed.get("current_state", {})
    changes = parsed.get("changes", [])
    if not isinstance(current_state, dict):
        current_state = {}
    if not isinstance(changes, list):
        changes = []

    # Fallback for Dota 2: if model missed structured state, ask a narrower
    # vision question only about scoreboard+clock.
    if discipline == "dota2":
        need_state = not (
            isinstance(current_state.get("score_radiant"), (int, float))
            and isinstance(current_state.get("score_dire"), (int, float))
        )
        if need_state:
            state_prompt = (
                "Ты видишь кадр Dota 2. Верни только JSON:\n"
                '{"current_state":{"score_radiant":-1,"score_dire":-1,"game_clock_sec":-1}}\n'
                "Извлеки только числа с HUD: убийства Radiant, убийства Dire, игровой таймер в секундах.\n"
                "Смотри именно верхнюю панель трансляции. Не придумывай и не копируй шаблонные значения.\n"
                "Если число не читается, поставь -1."
            )
            st_parsed, _st_err = call_ollama_vision_json(
                state_prompt, frame_bytes, ollama_model, use_format_json=True
            )
            if isinstance(st_parsed, dict):
                st = st_parsed.get("current_state")
                if isinstance(st, dict):
                    for key in ("score_radiant", "score_dire", "game_clock_sec"):
                        val = _safe_int(st.get(key))
                        if val is not None:
                            current_state[key] = val
        # Second pass on multi-crop HUD ensemble if values are missing/invalid/template-like.
        if _dota2_state_needs_hud_retry(current_state):
            current_state = _merge_dota2_hud_from_variants(
                current_state, frame_bytes, ollama_model, previous_state
            )

        # CV override: never trust LLM-provided timer for Dota2 HUD.
        # LLM can hallucinate minute digits (e.g. 92:08 instead of 9:33),
        # which then poisons downstream calibration/scoring.
        try:
            cv_timer = _dota2_timer_from_digit_classifier(frame_bytes, ollama_model)
            if cv_timer is None:
                cv_timer = _dota2_timer_from_center_rapidocr(frame_bytes)
            if cv_timer is not None and 0 <= cv_timer <= DOTA2_MAX_CLOCK_SEC:
                current_state["game_clock_sec"] = int(cv_timer)
                for ch in changes:
                    if isinstance(ch, dict):
                        ch["game_clock_sec"] = int(cv_timer)

            # Kill counters: best-effort CV OCR (can return None).
            cv_left = _dota2_side_kills_from_rapidocr(frame_bytes, side="left")
            if cv_left is not None and 0 <= cv_left <= 150:
                current_state["score_radiant"] = int(cv_left)
            cv_right = _dota2_side_kills_from_rapidocr(frame_bytes, side="right")
            if cv_right is not None and 0 <= cv_right <= 150:
                current_state["score_dire"] = int(cv_right)

            # Hard guard: drop any LLM hallucinated timer outside physical range.
            gc = _safe_int(current_state.get("game_clock_sec"))
            if gc is not None and not (0 <= gc <= DOTA2_MAX_CLOCK_SEC):
                current_state["game_clock_sec"] = -1
                for ch in changes:
                    if isinstance(ch, dict):
                        ch["game_clock_sec"] = -1
            sr = _safe_int(current_state.get("score_radiant"))
            sd = _safe_int(current_state.get("score_dire"))
            if sr is not None and not (0 <= sr <= 150):
                current_state["score_radiant"] = -1
            if sd is not None and not (0 <= sd <= 150):
                current_state["score_dire"] = -1
        except Exception:
            # If CV extraction fails, keep LLM values.
            pass
    return current_state, changes, "ok"


def normalize_and_filter_changes(
    discipline: str, previous_state: dict | None, current_state: dict | None, changes: list[dict]
) -> list[dict]:
    previous_state = previous_state or {}
    current_state = current_state or {}
    allowed_event_types = {
        item["event_type"] for item in DISCIPLINES.get(discipline, {}).get("prediction_templates", [])
    }
    # Additional dota2 stream events used by HUD pipeline/UI counters.
    if discipline == "dota2":
        allowed_event_types.update({"courier_kill"})
    normalized: list[dict] = []
    try:
        min_confidence = float(os.getenv("EVENT_CONFIDENCE_MIN", "0.4"))
    except ValueError:
        min_confidence = 0.4
    min_confidence = max(0.0, min(1.0, min_confidence))
    dota2_hud_clock_known = game_clock_seconds_from_state("dota2", current_state) is not None

    for raw in changes:
        if not isinstance(raw, dict):
            continue
        event_type = str(raw.get("event_type", "")).strip().lower()
        if event_type not in allowed_event_types:
            continue
        try:
            confidence = float(raw.get("confidence", 1.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < min_confidence:
            continue
        raw_v = _safe_int(raw.get("video_time_sec"))
        raw_model_video_time = max(0, raw_v if raw_v is not None else 0)
        scoring_sec = scoring_seconds_for_change(discipline, current_state, raw, raw_model_video_time)
        if scoring_sec < 0:
            continue
        # Avoid false positives like "kill @ 0:00" when Dota HUD clock is unreadable.
        description = str(raw.get("description", "")).strip()
        if (
            discipline == "dota2"
            and not dota2_hud_clock_known
            and scoring_sec == 0
            and not description.startswith("score_hash_only")
        ):
            continue
        # game_time_sec = match/broadcast clock (HUD). video_time_sec = VOD position for ETA scoring.
        row: dict = {
            "event_type": event_type,
            "game_time_sec": scoring_sec,
            "video_time_sec": int(max(0, raw_model_video_time)),
            "description": description,
            "confidence": confidence,
        }
        if discipline == "dota2":
            da = str(raw.get("dedup_anchor") or "").strip()
            if da:
                row["dedup_anchor"] = da
            s = str(raw.get("side") or "").strip()
            if s:
                row["side"] = s
        normalized.append(row)

    # Discipline-specific enrichment and sanity checks:
    if discipline == "football":
        prev_left = _safe_int(previous_state.get("score_left"))
        prev_right = _safe_int(previous_state.get("score_right"))
        curr_left = _safe_int(current_state.get("score_left"))
        curr_right = _safe_int(current_state.get("score_right"))

        # If score changed and model did not emit goal, inject it.
        if prev_left is not None and prev_right is not None and curr_left is not None and curr_right is not None:
            if (curr_left, curr_right) != (prev_left, prev_right):
                has_goal = any(item["event_type"] == "goal" for item in normalized)
                if not has_goal:
                    gs = game_clock_seconds_from_state("football", current_state)
                    inj_t = gs if gs is not None else (_safe_int(current_state.get("match_clock_sec")) or 0)
                    vod_inj = _vod_seek_seconds_from_state(current_state)
                    normalized.append(
                        {
                            "event_type": "goal",
                            "game_time_sec": inj_t,
                            "video_time_sec": vod_inj,
                            "description": f"score changed {prev_left}:{prev_right} -> {curr_left}:{curr_right}",
                            "confidence": 0.8,
                        }
                    )

    if discipline == "dota2":
        prev_r = _safe_int(previous_state.get("score_radiant"))
        prev_d = _safe_int(previous_state.get("score_dire"))
        curr_r = _safe_int(current_state.get("score_radiant"))
        curr_d = _safe_int(current_state.get("score_dire"))
        if prev_r is not None and prev_d is not None and curr_r is not None and curr_d is not None:
            if (curr_r, curr_d) != (prev_r, prev_d):
                has_kill = any(item["event_type"] == "kill" for item in normalized)
                if not has_kill:
                    gs = game_clock_seconds_from_state("dota2", current_state)
                    if gs is not None:
                        inj_t = gs
                        vod_inj = _vod_seek_seconds_from_state(current_state)
                        normalized.append(
                            {
                                "event_type": "kill",
                                "game_time_sec": inj_t,
                                "video_time_sec": vod_inj,
                                "description": f"kills changed {prev_r}:{prev_d} -> {curr_r}:{curr_d}",
                                "confidence": 0.8,
                            }
                        )

    # De-duplicate within this batch (dota2: keep distinct anchors at the same video second).
    dedup: dict[tuple, dict] = {}
    for item in normalized:
        if discipline == "dota2" and item.get("dedup_anchor"):
            key = (item["event_type"], int(item["video_time_sec"]), str(item["dedup_anchor"]))
        else:
            key = (item["event_type"], int(item["video_time_sec"]))
        if key not in dedup or item["confidence"] > dedup[key]["confidence"]:
            dedup[key] = item
    return list(dedup.values())


def _safe_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except Exception:
        return None


def build_leaderboard(db: Session, limit: int = 10) -> list[dict]:
    query = (
        select(User.nickname, func.coalesce(func.sum(ScoreLedger.delta), 0).label("score"))
        .outerjoin(ScoreLedger, ScoreLedger.user_id == User.id)
        .group_by(User.id)
        .order_by(func.coalesce(func.sum(ScoreLedger.delta), 0).desc(), User.nickname.asc())
        .limit(limit)
    )
    rows = db.execute(query).all()
    result = []
    for idx, row in enumerate(rows, start=1):
        result.append({"rank": idx, "nickname": row.nickname, "score": int(row.score)})
    return result


def score_submission(abs_error: int) -> int:
    """Legacy helper; kill ETA uses 30s band scoring instead."""
    if abs_error <= 5:
        return 15
    if abs_error <= 10:
        return 10
    if abs_error <= 15:
        return 5
    return 0


KILL_PRED_WINDOW_SEC = 30
KILL_BAND_EARLY_END = 9
KILL_BAND_MID_END = 20
# First VOD second after mid band (offsets 10..20): lock deferred early -> 5 pts
KILL_DEFERRED_LOCK_AT_OFFSET = KILL_BAND_MID_END + 1


def _parse_submission_meta(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        o = json.loads(raw)
        return o if isinstance(o, dict) else {}
    except Exception:
        return {}


def _kill_window_offset(event_vod_sec: int, w0: int) -> int:
    return int(event_vod_sec) - int(w0)


def finalize_deferred_early_kill_predictions(db: Session, video_time_seconds: float) -> list[dict]:
    """VOD passed the 10-20s sub-window: if only an early (0-9) kill was recorded, award 5 pts."""
    affected: list[dict] = []
    cur = float(video_time_seconds)
    pending_submissions = (
        db.query(PredictionSubmission, PredictionTemplate)
        .join(PredictionTemplate, PredictionTemplate.id == PredictionSubmission.prediction_template_id)
        .filter(PredictionSubmission.status == "pending")
        .filter(PredictionTemplate.event_type == "kill")
        .all()
    )
    for submission, _template in pending_submissions:
        meta = _parse_submission_meta(submission.meta_json)
        if not meta.get("deferred_early"):
            continue
        w0 = float(submission.eta_seconds)
        if cur + 1e-6 < w0 + float(KILL_DEFERRED_LOCK_AT_OFFSET):
            continue
        early_vod = int(meta.get("early_vod_sec", 0))
        user = db.get(User, submission.user_id)
        nickname = user.nickname if user else "?"
        delta = 5
        submission.status = "resolved"
        submission.meta_json = None
        db.add(
            ScoreLedger(
                user_id=submission.user_id,
                lobby_id=submission.lobby_id,
                source_type="prediction_resolved",
                source_id=submission.id,
                delta=delta,
            )
        )
        affected.append(
            {
                "user_id": submission.user_id,
                "nickname": nickname,
                "submission_id": submission.id,
                "delta": delta,
                "event_video_time_seconds": early_vod,
                "abs_error": _kill_window_offset(early_vod, int(w0)),
                "event_confidence": 0.0,
                "event_tier": "deferred_early",
                "event_window_sec": KILL_PRED_WINDOW_SEC,
                "within_event_window": True,
            }
        )
    if affected:
        db.commit()
    return affected


def resolve_expired_prediction_windows(db: Session, video_time_seconds: float, event_type: str = "kill") -> list[dict]:
    """After VOD passes w0+30: pure miss (0), or +5 if we only had a deferred early-band kill (fallback)."""
    affected: list[dict] = []
    pending_submissions = (
        db.query(PredictionSubmission, PredictionTemplate)
        .join(PredictionTemplate, PredictionTemplate.id == PredictionSubmission.prediction_template_id)
        .filter(PredictionSubmission.status == "pending")
        .filter(PredictionTemplate.event_type == event_type)
        .all()
    )

    for submission, _template in pending_submissions:
        cur = float(video_time_seconds)
        w0 = float(submission.eta_seconds)
        if cur <= w0 + float(KILL_PRED_WINDOW_SEC) + 1e-6:
            continue
        user = db.get(User, submission.user_id)
        nickname = user.nickname if user else "?"
        meta = _parse_submission_meta(submission.meta_json)

        if meta.get("deferred_early"):
            early_vod = int(meta.get("early_vod_sec", 0))
            delta = 5
            submission.status = "resolved"
            submission.meta_json = None
            db.add(
                ScoreLedger(
                    user_id=submission.user_id,
                    lobby_id=submission.lobby_id,
                    source_type="prediction_resolved",
                    source_id=submission.id,
                    delta=delta,
                )
            )
            affected.append(
                {
                    "user_id": submission.user_id,
                    "nickname": nickname,
                    "submission_id": submission.id,
                    "delta": delta,
                    "event_video_time_seconds": early_vod,
                    "abs_error": _kill_window_offset(early_vod, int(w0)),
                    "event_confidence": 0.0,
                    "event_tier": "deferred_early_expiry",
                    "event_window_sec": KILL_PRED_WINDOW_SEC,
                    "within_event_window": True,
                }
            )
            continue

        submission.status = "resolved"
        affected.append(
            {
                "user_id": submission.user_id,
                "nickname": nickname,
                "submission_id": submission.id,
                "delta": 0,
                "event_video_time_seconds": int(video_time_seconds),
                "abs_error": int(max(0.0, cur - w0)),
                "event_confidence": 0.0,
                "event_tier": "expired",
                "event_window_sec": KILL_PRED_WINDOW_SEC,
                "within_event_window": False,
            }
        )

    if affected:
        db.commit()
    return affected


def tick_kill_prediction_resolution(db: Session, video_time_seconds: float) -> list[dict]:
    """Run after playback tick: finalize deferred early kills, then expire untouched windows."""
    out: list[dict] = []
    out.extend(finalize_deferred_early_kill_predictions(db, video_time_seconds))
    out.extend(resolve_expired_prediction_windows(db, video_time_seconds, event_type="kill"))
    return out


def _event_confidence_and_tier(raw_payload: object) -> tuple[float, str]:
    """Extract confidence/tier from payload with safe fallbacks."""
    payload: dict = {}
    if isinstance(raw_payload, dict):
        payload = raw_payload
    elif isinstance(raw_payload, str) and raw_payload.strip():
        try:
            decoded = json.loads(raw_payload)
            if isinstance(decoded, dict):
                payload = decoded
        except Exception:
            payload = {}

    try:
        confidence = float(payload.get("event_confidence", payload.get("confidence", 0.8)))
    except (TypeError, ValueError):
        confidence = 0.8
    confidence = max(0.0, min(1.0, confidence))

    tier = str(payload.get("event_tier", "")).strip().lower()
    if tier not in {"high", "medium", "low"}:
        if confidence >= 0.8:
            tier = "high"
        elif confidence >= 0.55:
            tier = "medium"
        else:
            tier = "low"
    return confidence, tier


def _tier_window_and_weight(event_tier: str) -> tuple[int, float]:
    """Return scoring window and weight multiplier for compatibility."""
    if event_tier == "high":
        return KILL_PRED_WINDOW_SEC, 1.0
    if event_tier == "medium":
        return KILL_PRED_WINDOW_SEC, 1.0
    if event_tier == "low":
        return KILL_PRED_WINDOW_SEC, 1.0
    return KILL_PRED_WINDOW_SEC, 1.0


def register_detected_event_and_score(
    db: Session, event_type: str, video_time_seconds: int, raw_payload: str = "{}"
) -> list[dict]:
    """video_time_seconds is VOD time; eta_seconds is start of the 30s answer window on the same axis."""
    event = DetectedEvent(event_type=event_type, video_time_seconds=video_time_seconds, raw_payload=raw_payload)
    db.add(event)
    db.commit()
    db.refresh(event)

    affected: list[dict] = []
    pending_submissions = (
        db.query(PredictionSubmission, PredictionTemplate)
        .join(PredictionTemplate, PredictionTemplate.id == PredictionSubmission.prediction_template_id)
        .filter(PredictionSubmission.status == "pending")
        .filter(PredictionTemplate.event_type == event_type)
        .all()
    )

    event_confidence, event_tier = _event_confidence_and_tier(raw_payload)
    event_window_sec, tier_weight = _tier_window_and_weight(event_tier)

    for submission, _template in pending_submissions:
        user = db.get(User, submission.user_id)
        nickname = user.nickname if user else "?"
        if event_type == "team_wipe":
            base_delta = 20 if submission.eta_seconds == -1 else 0
            delta = int(round(float(base_delta) * float(tier_weight))) if base_delta > 0 else 0
            abs_err: int | None = None
            within_window = bool(delta > 0)
            submission.meta_json = None
            submission.status = "resolved"
            if delta > 0:
                db.add(
                    ScoreLedger(
                        user_id=submission.user_id,
                        lobby_id=submission.lobby_id,
                        source_type="prediction_resolved",
                        source_id=submission.id,
                        delta=delta,
                    )
                )
            affected.append(
                {
                    "user_id": submission.user_id,
                    "nickname": nickname,
                    "submission_id": submission.id,
                    "delta": delta,
                    "event_video_time_seconds": video_time_seconds,
                    "abs_error": abs_err,
                    "event_confidence": round(float(event_confidence), 4),
                    "event_tier": event_tier,
                    "event_window_sec": int(event_window_sec),
                    "within_event_window": bool(within_window),
                }
            )
            continue

        T = int(video_time_seconds)
        w0 = int(submission.eta_seconds)
        if not (w0 <= T <= w0 + KILL_PRED_WINDOW_SEC):
            continue
        off = _kill_window_offset(T, w0)
        meta = _parse_submission_meta(submission.meta_json)

        if 0 <= off <= KILL_BAND_EARLY_END:
            if meta.get("deferred_early"):
                continue
            submission.meta_json = json.dumps({"deferred_early": True, "early_vod_sec": T})
            continue

        if 10 <= off <= KILL_BAND_MID_END:
            delta = 15
        elif KILL_BAND_MID_END < off <= KILL_PRED_WINDOW_SEC:
            delta = 5
        else:
            continue

        submission.meta_json = None
        submission.status = "resolved"
        if delta > 0:
            db.add(
                ScoreLedger(
                    user_id=submission.user_id,
                    lobby_id=submission.lobby_id,
                    source_type="prediction_resolved",
                    source_id=submission.id,
                    delta=delta,
                )
            )
        affected.append(
            {
                "user_id": submission.user_id,
                "nickname": nickname,
                "submission_id": submission.id,
                "delta": delta,
                "event_video_time_seconds": T,
                "abs_error": off,
                "event_confidence": round(float(event_confidence), 4),
                "event_tier": event_tier,
                "event_window_sec": KILL_PRED_WINDOW_SEC,
                "within_event_window": True,
            }
        )

    db.commit()
    return affected


def register_detected_event_and_score(
    db: Session, event_type: str, video_time_seconds: int, raw_payload: str = "{}"
) -> list[dict]:
    """video_time_seconds is VOD playback position (same axis as PredictionSubmission.eta_seconds)."""
    event = DetectedEvent(event_type=event_type, video_time_seconds=video_time_seconds, raw_payload=raw_payload)
    db.add(event)
    db.commit()
    db.refresh(event)

    affected = []
    pending_submissions = (
        db.query(PredictionSubmission, PredictionTemplate)
        .join(PredictionTemplate, PredictionTemplate.id == PredictionSubmission.prediction_template_id)
        .filter(PredictionSubmission.status == "pending")
        .filter(PredictionTemplate.event_type == event_type)
        .all()
    )

    event_confidence, event_tier = _event_confidence_and_tier(raw_payload)
    event_window_sec, tier_weight = _tier_window_and_weight(event_tier)

    for submission, _template in pending_submissions:
        user = db.get(User, submission.user_id)
        nickname = user.nickname if user else "?"
        if event_type == "team_wipe":
            # Legacy branch kept for compatibility.
            base_delta = 20 if submission.eta_seconds == -1 else 0
            delta = int(round(float(base_delta) * float(tier_weight))) if base_delta > 0 else 0
            abs_err: int | None = None
            within_window = bool(delta > 0)
        else:
            # eta_seconds = VOD start of 15s slot; only this kill can resolve that submission if it falls in [-5, +15]s.
            # Otherwise leave pending (do not mark miss): another kill must not close a future window early.
            delta_sec = float(video_time_seconds) - float(submission.eta_seconds)
            if not (-5.0 <= delta_sec <= 15.0):
                continue
            within_window = True
            if delta_sec >= 0:
                err_for_points = int(min(15, delta_sec))
            else:
                err_for_points = int(min(15, round(abs(delta_sec))))
            base_delta = score_submission(err_for_points)
            delta = int(base_delta)
            abs_err = int(round(abs(delta_sec)))
            event_window_sec = 15

        submission.status = "resolved"
        if delta > 0:
            ledger = ScoreLedger(
                user_id=submission.user_id,
                lobby_id=submission.lobby_id,
                source_type="prediction_resolved",
                source_id=submission.id,
                delta=delta,
            )
            db.add(ledger)

        affected.append(
            {
                "user_id": submission.user_id,
                "nickname": nickname,
                "submission_id": submission.id,
                "delta": delta,
                "event_video_time_seconds": video_time_seconds,
                "abs_error": abs_err,
                "event_confidence": round(float(event_confidence), 4),
                "event_tier": event_tier,
                "event_window_sec": int(event_window_sec),
                "within_event_window": bool(within_window),
            }
        )

    db.commit()
    return affected

