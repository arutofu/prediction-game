# -*- coding: cp1251 -*-
import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, SessionLocal, engine, ensure_lobby_columns, ensure_prediction_submissions_columns
from .deps import get_current_user, get_db
from .disputes import (
    choose_dispute_outcome,
    enrich_feed_items_with_dispute_info,
    ensure_dispute_schema,
    list_recent_disputes,
    open_submission_dispute,
    vote_dispute,
)
from .event_pipeline import pipeline_manager
from .models import Lobby, LobbyMember, LobbyState, PredictionSubmission, PredictionTemplate, User
from .prediction_feed import append_prediction_feed_item, apply_scoring_to_feed, recent_prediction_feed
from .stream_log import get_stream_log_items
from .playback_sync import (
    get_latest_playback_position,
    get_playback_is_playing,
    reset_playback_sync,
    set_playback_position,
)
from .process_cleanup import install_process_cleanup, terminate_media_children
from .runtime_reset import apply_startup_runtime_reset
from .schemas import (
    LeaderboardOut,
    LobbyCreateIn,
    LobbyJoinOut,
    LobbyListOut,
    LobbyReadyIn,
    LobbyStateOut,
    LoginIn,
    PlaybackSyncIn,
    PredictionSubmitIn,
    PredictionSubmitOut,
    PredictionsOut,
    RegisterIn,
    SetVideoIn,
    TokenOut,
    UserOut,
)
from .security import create_access_token, hash_password, verify_password
from .services import (
    FRAME_EXTRACT_BUILD,
    FRAME_EXTRACT_BUILT_AT,
    _ffmpeg_executable,
    available_disciplines,
    build_leaderboard,
    detect_discipline_from_video,
    get_user_lobby,
    get_user_lobby_member,
    get_or_create_lobby,
    join_lobby,
    leave_lobby,
    lobby_scores_by_user_id,
    list_lobbies_snapshot,
    clear_lobby_members_and_delete_lobby,
    create_lobby,
    delete_lobby_if_no_members,
    set_member_connection_state,
    is_supported_video_url,
    publish_templates,
    register_detected_event_and_score,
    reset_lobby_session_state,
    reset_predictions,
    tick_kill_prediction_resolution,
)
from .ws import ws_manager

_lobby_ws_purge_tasks: dict[str, asyncio.Task[None]] = {}


def _cancel_lobby_ws_purge_schedule(lobby_id: str) -> None:
    lid = str(lobby_id)
    task = _lobby_ws_purge_tasks.pop(lid, None)
    if task is not None and not task.done():
        task.cancel()


def _schedule_lobby_purge_if_still_empty(lobby_id: str) -> None:
    lid = str(lobby_id)
    if ws_manager.lobby_websocket_count(lid) > 0:
        return
    _cancel_lobby_ws_purge_schedule(lid)

    async def _purge_after_grace() -> None:
        try:
            await asyncio.sleep(settings.lobby_ws_empty_grace_seconds)
            if ws_manager.lobby_websocket_count(lid) > 0:
                return
            db = SessionLocal()
            try:
                clear_lobby_members_and_delete_lobby(db, lid)
            finally:
                db.close()
        except asyncio.CancelledError:
            raise
        finally:
            existing = _lobby_ws_purge_tasks.get(lid)
            if existing is asyncio.current_task():
                _lobby_ws_purge_tasks.pop(lid, None)

    loop = asyncio.get_running_loop()
    _lobby_ws_purge_tasks[lid] = loop.create_task(_purge_after_grace())


def _sync_active_users_with_ws(lobby: LobbyState) -> int:
    lobby.active_users_count = len(ws_manager.active_connections)
    return lobby.active_users_count


async def _broadcast_scoring_rows(rows: list[dict]) -> None:
    for row in rows:
        await ws_manager.broadcast({"type": "score_updated", "payload": row})


async def _broadcast_playback_mirror(payload: dict, lobby_id: str | None = None) -> None:
    msg = {"type": "playback_sync_broadcast", "payload": payload}
    if lobby_id:
        await ws_manager.broadcast_lobby(lobby_id, msg)
        return
    await ws_manager.broadcast(msg)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _members_for_lobby(db: Session, lobby_id: str) -> list[LobbyMember]:
    return db.query(LobbyMember).filter(LobbyMember.lobby_id == str(lobby_id)).all()


def _sync_lobby_state_machine(db: Session, lobby: Lobby) -> dict:
    members = _members_for_lobby(db, lobby.id)
    total = len(members)
    ready_count = sum(1 for m in members if m.is_ready)
    now = _utcnow()
    countdown_left = None
    if lobby.status == "playing":
        return {"ready_count": ready_count, "total": total, "countdown_left": countdown_left}

    if total == 0:
        lobby.status = "free"
        lobby.countdown_started_at = None
    elif total <= 2:
        lobby.status = "waiting_ready"
        lobby.countdown_started_at = None
        if ready_count == total:
            lobby.status = "playing"
            lobby.started_at = now
    else:
        if ready_count >= 2 and lobby.countdown_started_at is None:
            lobby.countdown_started_at = now
            lobby.status = "countdown"
        if lobby.countdown_started_at is not None and lobby.status != "playing":
            elapsed = int((now - lobby.countdown_started_at.replace(tzinfo=timezone.utc)).total_seconds())
            countdown_left = max(0, 30 - elapsed)
            if ready_count == total:
                lobby.status = "playing"
                lobby.started_at = now
                lobby.countdown_started_at = None
                countdown_left = 0
            elif elapsed >= 30:
                to_kick = [m for m in members if not m.is_ready]
                for m in to_kick:
                    db.delete(m)
                db.flush()
                if db.query(LobbyMember).filter(LobbyMember.lobby_id == lobby.id).count() == 0:
                    lid = lobby.id
                    db.commit()
                    delete_lobby_if_no_members(db, lid)
                    return {"ready_count": 0, "total": 0, "countdown_left": None}
                lobby.status = "playing"
                lobby.started_at = now
                lobby.countdown_started_at = None
                countdown_left = 0
        elif lobby.countdown_started_at is None:
            lobby.status = "waiting_ready"
    db.commit()
    return {"ready_count": ready_count, "total": total, "countdown_left": countdown_left}


def _lobby_member_snapshot_payload(db: Session, lobby: Lobby) -> dict | None:
    """Полный снимок для WS lobby_member_updated (совпадает по полям с GET /lobbies/{id}/state). None если лобби удалено (например после кика всех)."""
    lid = lobby.id
    computed = _sync_lobby_state_machine(db, lobby)
    if db.get(Lobby, lid) is None:
        return None
    members = _members_for_lobby(db, lid)
    user_ids = [m.user_id for m in members]
    users = (
        {u.id: u.nickname for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}
    )
    lobby_scores = lobby_scores_by_user_id(db, lid)
    return {
        "lobby_id": lid,
        "name": lobby.name,
        "status": lobby.status,
        "playback_mode": lobby.playback_mode,
        "ready_count": computed["ready_count"],
        "players_count": len(members),
        "countdown_left": computed["countdown_left"],
        "members": [
            {
                "user_id": m.user_id,
                "nickname": users.get(m.user_id, m.user_id),
                "is_ready": m.is_ready,
                "connection_state": m.connection_state,
                "lobby_score": lobby_scores.get(m.user_id, 0),
            }
            for m in members
        ],
    }


async def _broadcast_lobby_member_ws(lobby_id: str) -> None:
    db = SessionLocal()
    try:
        lobby = db.get(Lobby, lobby_id)
        if lobby is None:
            return
        payload = _lobby_member_snapshot_payload(db, lobby)
        if payload is None:
            return
        await ws_manager.broadcast_lobby(
            lobby_id,
            {"type": "lobby_member_updated", "payload": payload},
        )
    finally:
        db.close()


app = FastAPI(title="AI Prediction Game API")

install_process_cleanup()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_MEDIA_ROOT = Path(__file__).resolve().parent.parent.parent / "local_video"
if _MEDIA_ROOT.is_dir():
    app.mount("/media", StaticFiles(directory=str(_MEDIA_ROOT)), name="media")


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)
    ensure_prediction_submissions_columns()
    ensure_lobby_columns()
    ensure_dispute_schema()
    with Session(bind=engine) as db:
        apply_startup_runtime_reset(db)


@app.on_event("shutdown")
async def shutdown() -> None:
    await pipeline_manager.stop()
    terminate_media_children()


@app.get("/health")
def health() -> dict:
    """Expose frame extraction build metadata and ffmpeg path."""
    ff = _ffmpeg_executable()
    return {
        "status": "ok",
        "frame_extract_build": FRAME_EXTRACT_BUILD,
        "frame_extract_built_at": FRAME_EXTRACT_BUILT_AT,
        "ffmpeg_path": ff,
        "clears_runtime_on_startup": True,
        "keep_lobby_session": os.getenv("AI_GAME_KEEP_LOBBY_SESSION", "").strip().lower()
        in ("1", "true", "yes"),
    }


@app.post("/api/v1/auth/register", response_model=UserOut, status_code=201)
def register(payload: RegisterIn, db: Session = Depends(get_db)) -> UserOut:
    exists = db.query(User).filter(User.nickname == payload.nickname).first()
    if exists:
        raise HTTPException(status_code=409, detail="Nickname already exists")

    user = User(nickname=payload.nickname, password_hash=hash_password(payload.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserOut(user_id=user.id, nickname=user.nickname)


@app.post("/api/v1/auth/login", response_model=TokenOut)
def login(payload: LoginIn, db: Session = Depends(get_db)) -> TokenOut:
    user = db.query(User).filter(User.nickname == payload.nickname).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid nickname or password")

    token = create_access_token(user.id)
    return TokenOut(access_token=token, user=UserOut(user_id=user.id, nickname=user.nickname))


@app.get("/api/v1/lobbies", response_model=LobbyListOut)
def lobbies_list(_: User = Depends(get_current_user), db: Session = Depends(get_db)) -> LobbyListOut:
    return LobbyListOut(items=list_lobbies_snapshot(db))


@app.post("/api/v1/lobbies", response_model=LobbyJoinOut, status_code=201)
async def lobbies_create(
    payload: LobbyCreateIn,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LobbyJoinOut:
    lobby = create_lobby(db, payload.name, payload.max_players, payload.playback_mode)
    join_lobby(db, lobby.id, user.id)
    background_tasks.add_task(_broadcast_lobby_member_ws, lobby.id)
    return LobbyJoinOut(lobby_id=lobby.id, joined=True)


@app.post("/api/v1/lobbies/{lobby_id}/join", response_model=LobbyJoinOut)
async def lobbies_join(
    lobby_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LobbyJoinOut:
    try:
        lobby, _member = join_lobby(db, lobby_id, user.id)
    except ValueError as exc:
        detail = str(exc)
        status_code = 409
        if detail == "lobby_not_found":
            status_code = 404
        raise HTTPException(status_code=status_code, detail=detail)
    _sync_lobby_state_machine(db, lobby)
    background_tasks.add_task(_broadcast_lobby_member_ws, lobby.id)
    return LobbyJoinOut(lobby_id=lobby.id, joined=True)


@app.post("/api/v1/lobbies/{lobby_id}/leave", response_model=LobbyJoinOut)
async def lobbies_leave(
    lobby_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> LobbyJoinOut:
    left = leave_lobby(db, user.id)
    if left:
        background_tasks.add_task(_broadcast_lobby_member_ws, left)
    return LobbyJoinOut(lobby_id=lobby_id if left is None else left, joined=False)


@app.post("/api/v1/lobbies/{lobby_id}/ready")
async def lobbies_ready(
    lobby_id: str,
    payload: LobbyReadyIn,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    lobby = db.get(Lobby, lobby_id)
    if not lobby:
        raise HTTPException(status_code=404, detail="lobby_not_found")
    member = (
        db.query(LobbyMember)
        .filter(LobbyMember.lobby_id == lobby_id)
        .filter(LobbyMember.user_id == user.id)
        .first()
    )
    if not member:
        raise HTTPException(status_code=403, detail="not_lobby_member")
    if payload.ready is False and lobby.countdown_started_at is not None:
        raise HTTPException(status_code=409, detail="cannot_unready_after_countdown")
    member.is_ready = bool(payload.ready)
    db.commit()
    state = _sync_lobby_state_machine(db, lobby)
    background_tasks.add_task(_broadcast_lobby_member_ws, lobby_id)
    return {"ok": True, **state}


@app.get("/api/v1/lobbies/{lobby_id}/state")
def lobby_state_snapshot(lobby_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    lobby = db.get(Lobby, lobby_id)
    if not lobby:
        raise HTTPException(status_code=404, detail="lobby_not_found")
    member = (
        db.query(LobbyMember)
        .filter(LobbyMember.lobby_id == lobby_id)
        .filter(LobbyMember.user_id == user.id)
        .first()
    )
    if not member:
        raise HTTPException(status_code=403, detail="not_lobby_member")
    computed = _sync_lobby_state_machine(db, lobby)
    members = _members_for_lobby(db, lobby_id)
    users = {u.id: u.nickname for u in db.query(User).filter(User.id.in_([m.user_id for m in members])).all()} if members else {}
    lobby_scores = lobby_scores_by_user_id(db, lobby_id)
    return {
        "lobby_id": lobby.id,
        "name": lobby.name,
        "status": lobby.status,
        "playback_mode": lobby.playback_mode,
        "ready_count": computed["ready_count"],
        "players_count": len(members),
        "countdown_left": computed["countdown_left"],
        "members": [
            {
                "user_id": m.user_id,
                "nickname": users.get(m.user_id, m.user_id),
                "is_ready": m.is_ready,
                "connection_state": m.connection_state,
                "lobby_score": lobby_scores.get(m.user_id, 0),
            }
            for m in members
        ],
    }


@app.get("/api/v1/lobbies/{lobby_id}/round-state")
def lobby_round_state(lobby_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    lobby = db.get(Lobby, lobby_id)
    if not lobby:
        raise HTTPException(status_code=404, detail="lobby_not_found")
    member = (
        db.query(LobbyMember)
        .filter(LobbyMember.lobby_id == lobby_id)
        .filter(LobbyMember.user_id == user.id)
        .first()
    )
    if not member:
        raise HTTPException(status_code=403, detail="not_lobby_member")
    now = _utcnow()
    round_sec = 0
    if lobby.started_at:
        round_sec = max(0, int((now - lobby.started_at.replace(tzinfo=timezone.utc)).total_seconds()))
    return {
        "lobby_id": lobby.id,
        "status": lobby.status,
        "playback_mode": lobby.playback_mode,
        "is_playing": lobby.status == "playing",
        "round_position_sec": round_sec,
    }


@app.get("/api/v1/lobby/state", response_model=LobbyStateOut)
def lobby_state(_: User = Depends(get_current_user), db: Session = Depends(get_db)) -> LobbyStateOut:
    lobby = get_or_create_lobby(db)
    return LobbyStateOut(
        status=lobby.status,
        active_users=lobby.active_users_count,
        video_url=lobby.current_video_url,
        discipline=lobby.current_discipline,
        leaderboard_top10=build_leaderboard(db),
    )


@app.post("/api/v1/lobby/video", status_code=202)
async def set_lobby_video(payload: SetVideoIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    if not is_supported_video_url(payload.video_url):
        raise HTTPException(
            status_code=400,
            detail="���������������� URL. YouTube/Rutube ��� ��������� ����: http://127.0.0.1:8088/media/video_dota2.mp4",
        )

    lobby = get_user_lobby(db, user.id)
    if lobby is None:
        raise HTTPException(status_code=409, detail="join_lobby_first")
    if lobby.status != "playing":
        raise HTTPException(status_code=409, detail="lobby_not_playing")
    reset_predictions(db)
    reset_playback_sync(lobby.id)
    discipline, confidence, reason = detect_discipline_from_video(payload.video_url)
    if discipline == "unknown":
        await ws_manager.broadcast(
            {
                "type": "discipline_detection_failed",
                "payload": {"reason": reason, "confidence": confidence, "video_url": payload.video_url},
            }
        )
        raise HTTPException(
            status_code=400,
            detail="�� ������� ���������� ����������. ����� ������� HUD/����� ��� ����� ����������� ����.",
        )

    lobby.current_video_url = payload.video_url
    lobby.current_discipline = discipline
    # Keep round state in "playing": frontend gates video controls/render on this status.
    lobby.status = "playing"
    db.commit()

    templates = publish_templates(db, discipline, lobby_id=lobby.id)

    await ws_manager.broadcast_lobby(
        lobby.id,
        {
            "type": "lobby_state_updated",
            "payload": {"status": lobby.status, "video_url": lobby.current_video_url, "discipline": discipline},
        }
    )
    await ws_manager.broadcast_lobby(
        lobby.id,
        {
            "type": "discipline_detected",
            "payload": {"discipline": discipline, "confidence": confidence, "reason": reason},
        }
    )
    await ws_manager.broadcast_lobby(
        lobby.id,
        {
            "type": "predictions_published",
            "payload": {
                "items": [
                    {"prediction_id": item.id, "title": item.title, "event_type": item.event_type} for item in templates
                ]
            },
        }
    )
    pipeline_ok = await pipeline_manager.start(payload.video_url, discipline)
    if pipeline_ok:
        await ws_manager.broadcast_lobby(
            lobby.id,
            {"type": "pipeline_started", "payload": {"discipline": discipline, "video_url": payload.video_url}}
        )
    return {"message": "Video accepted and processing started"}


@app.get("/api/v1/disciplines")
def disciplines(_: User = Depends(get_current_user)) -> dict:
    return {"items": available_disciplines()}


@app.get("/api/v1/predictions/active", response_model=PredictionsOut)
def active_predictions(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> PredictionsOut:
    lobby = get_user_lobby(db, user.id)
    if lobby is None:
        return PredictionsOut(discipline=None, items=[])
    items = (
        db.query(PredictionTemplate)
        .filter(PredictionTemplate.is_active.is_(True))
        .filter(PredictionTemplate.lobby_id == lobby.id)
        .all()
    )
    return PredictionsOut(
        discipline=lobby.current_discipline,
        items=[{"prediction_id": it.id, "title": it.title, "event_type": it.event_type} for it in items],
    )


@app.get("/api/v1/predictions/recent")
def recent_predictions(
    background_tasks: BackgroundTasks,
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    cur_pos = get_latest_playback_position()
    if cur_pos is not None:
        resolved = tick_kill_prediction_resolution(db, float(cur_pos))
        if resolved:
            apply_scoring_to_feed(resolved)
            background_tasks.add_task(_broadcast_scoring_rows, resolved)
    items = list(reversed(recent_prediction_feed))
    enrich_feed_items_with_dispute_info(db, items)
    return {"items": items}


@app.get("/api/v1/lobby/playback-state")
def lobby_playback_state(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """Текущее положение и состояние play/pause общего плеера для новых вкладок."""
    lobby = get_user_lobby(db, user.id)
    lobby_id = lobby.id if lobby else "default"
    pos = get_latest_playback_position(lobby_id)
    return {
        "position_sec": pos,
        "is_playing": get_playback_is_playing(lobby_id),
    }


@app.post("/api/v1/lobby/playback-sync", status_code=204)
async def sync_playback(
    background_tasks: BackgroundTasks,
    payload: PlaybackSyncIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """������� ������� ����������� ������ (������� VOD) � ��� ����� ����� ����������."""
    lobby = get_user_lobby(db, user.id)
    mode = payload.mode or "tick"
    lid = lobby.id if lobby else "default"
    requested_pos = float(payload.position_sec)
    is_playing = bool(payload.is_playing)
    if lobby and lobby.playback_mode == "live_locked":
        cur_live_pos = get_latest_playback_position(lid)
        if mode == "command":
            # Разрешаем только play/pause без перемотки: позиция должна быть около текущей синхронизации.
            if cur_live_pos is not None and abs(requested_pos - float(cur_live_pos)) > 2.5:
                return
        else:
            # Тики: не даём «перематывать» через рассинхрон, реальный play/pause с клиента сохраняем.
            if cur_live_pos is not None:
                requested_pos = max(float(cur_live_pos), min(requested_pos, float(cur_live_pos) + 3.0))
    accepted = set_playback_position(
        requested_pos,
        lobby_id=lid,
        user_id=str(user.id),
        client_id=payload.client_id,
        is_playing=is_playing,
    )
    is_command = mode == "command"
    # Только явные команды (play/pause/seek) зеркалятся по WebSocket; тики нужны лишь для пайплайна.
    if accepted and is_command:
        background_tasks.add_task(
            _broadcast_playback_mirror,
            {
                "position_sec": requested_pos,
                "is_playing": is_playing,
                "client_id": payload.client_id,
            },
            lobby.id if lobby else None,
        )
    cur_pos = get_latest_playback_position(lid)
    if cur_pos is not None:
        db = SessionLocal()
        try:
            resolved = tick_kill_prediction_resolution(db, float(cur_pos))
            if resolved:
                apply_scoring_to_feed(resolved)
                background_tasks.add_task(_broadcast_scoring_rows, resolved)
        finally:
            db.close()


@app.get("/api/v1/lobby/stream-log")
def stream_log(_: User = Depends(get_current_user)) -> dict:
    """������� ������� ������/���������� (��������� ����� �� �������); �� �������� ��� ������������ ��������."""
    return {"items": get_stream_log_items(150)}


@app.get("/api/v1/disputes/recent")
def recent_disputes(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return {"items": list_recent_disputes(db, viewer_user_id=user.id, limit=40)}


@app.post("/api/v1/disputes/submission/{submission_id}/open")
async def open_dispute_submission(
    submission_id: str,
    event_video_time_seconds: int | None = None,
    awarded_delta: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    try:
        item = open_submission_dispute(
            db,
            submission_id=submission_id,
            user_id=user.id,
            event_video_time_seconds=event_video_time_seconds,
            awarded_delta=awarded_delta,
        )
    except ValueError as exc:
        detail = str(exc)
        if detail == "submission_not_found":
            raise HTTPException(status_code=404, detail=detail)
        if detail == "dispute_already_exists":
            raise HTTPException(status_code=409, detail=detail)
        raise HTTPException(status_code=409, detail=detail)
    await ws_manager.broadcast({"type": "dispute_updated", "payload": item})
    return {"item": item}


@app.post("/api/v1/disputes/{dispute_id}/choose")
async def choose_dispute(
    dispute_id: str,
    proposed_delta: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    try:
        item = choose_dispute_outcome(db, dispute_id=dispute_id, user_id=user.id, proposed_delta=int(proposed_delta))
    except ValueError as exc:
        detail = str(exc)
        if detail == "dispute_not_found":
            raise HTTPException(status_code=404, detail=detail)
        if detail in {"forbidden"}:
            raise HTTPException(status_code=403, detail=detail)
        raise HTTPException(status_code=409, detail=detail)
    await ws_manager.broadcast({"type": "dispute_updated", "payload": item})
    return {"item": item}


@app.post("/api/v1/disputes/{dispute_id}/vote")
async def vote_dispute_item(
    dispute_id: str,
    decision: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    try:
        item = vote_dispute(db, dispute_id=dispute_id, user_id=user.id, decision=decision)
    except ValueError as exc:
        detail = str(exc)
        if detail == "dispute_not_found":
            raise HTTPException(status_code=404, detail=detail)
        if detail in {"initiator_cannot_vote"}:
            raise HTTPException(status_code=403, detail=detail)
        raise HTTPException(status_code=409, detail=detail)
    await ws_manager.broadcast({"type": "dispute_updated", "payload": item})
    return {"item": item}


@app.post("/api/v1/predictions/submit", response_model=PredictionSubmitOut, status_code=201)
async def submit_prediction(
    payload: PredictionSubmitIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> PredictionSubmitOut:
    lobby = get_user_lobby(db, user.id)
    if lobby is None:
        raise HTTPException(status_code=409, detail="join_lobby_first")
    item = db.get(PredictionTemplate, payload.prediction_id)
    if not item or not item.is_active or item.lobby_id != lobby.id:
        raise HTTPException(status_code=404, detail="Prediction template not found")

    if payload.eta_seconds is None:
        raise HTTPException(status_code=400, detail="Start second of the 30-second prediction window is required.")
    eta_seconds = int(payload.eta_seconds)
    w0 = eta_seconds
    hi = w0 + 30
    mm0, ss0 = w0 // 60, w0 % 60
    mm1, ss1 = hi // 60, hi % 60
    answer_display = f"{mm0:02d}:{ss0:02d} - {mm1:02d}:{ss1:02d}"


    submission = PredictionSubmission(
        lobby_id=lobby.id,
        prediction_template_id=item.id,
        user_id=user.id,
        eta_seconds=eta_seconds,
        status="pending",
    )
    db.add(submission)
    db.commit()
    db.refresh(submission)

    feed_item = {
        "submission_id": submission.id,
        "nickname": user.nickname,
        "prediction_title": item.title,
        "answer": answer_display,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "points_awarded": None,
        "event_time_seconds": None,
        "abs_error_seconds": None,
        "resolution_status": "pending",
    }
    append_prediction_feed_item(feed_item)
    if lobby:
        await ws_manager.broadcast_lobby(lobby.id, {"type": "prediction_submitted", "payload": feed_item})
    else:
        await ws_manager.broadcast({"type": "prediction_submitted", "payload": feed_item})
    return PredictionSubmitOut(submission_id=submission.id, accepted=True)


@app.get("/api/v1/leaderboard/top10", response_model=LeaderboardOut)
def top10(_: User = Depends(get_current_user), db: Session = Depends(get_db)) -> LeaderboardOut:
    return LeaderboardOut(items=build_leaderboard(db), updated_at=datetime.now(timezone.utc))


@app.post("/api/v1/simulate/event")
async def simulate_event(
    event_type: str,
    video_time_seconds: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    # Prototype-only: injects one "detected" event at video_time_seconds and resolves all pending
    # submissions for that event_type. Re-clicking does nothing if nothing is still pending.
    del user
    pending_before = (
        db.query(PredictionSubmission)
        .join(PredictionTemplate, PredictionTemplate.id == PredictionSubmission.prediction_template_id)
        .filter(PredictionSubmission.status == "pending")
        .filter(PredictionTemplate.event_type == event_type)
        .count()
    )
    affected = register_detected_event_and_score(db, event_type=event_type, video_time_seconds=video_time_seconds)
    apply_scoring_to_feed(affected)

    for row in affected:
        await ws_manager.broadcast({"type": "score_updated", "payload": row})

    await ws_manager.broadcast({"type": "leaderboard_updated", "payload": {"top10": build_leaderboard(db)}})
    first = affected[0] if affected else {}
    await ws_manager.broadcast(
        {
            "type": "event_detected",
            "payload": {
                "event_type": event_type,
                "video_time_sec": video_time_seconds,
                "game_time_sec": video_time_seconds,
                "source": "simulate",
                "event_confidence": first.get("event_confidence"),
                "event_tier": first.get("event_tier"),
                "event_window_sec": first.get("event_window_sec"),
            },
        }
    )
    hint = None
    if pending_before == 0:
        hint = (
            "�� ���� �������� (pending) ������������ ��� ����� ���� ������� � "
            "��������� ������������ ����� ��� �������� ������ ���."
        )
    elif not affected:
        hint = "������� ��������, �� ������ ��� ���������� ���� (����������)."
    return {
        "message": "Event simulated",
        "affected": affected,
        "debug": {
            "event_time_seconds": video_time_seconds,
            "pending_before": pending_before,
            "resolved_count": len(affected),
            "hint": hint,
        },
    }


@app.websocket("/ws/lobby")
async def lobby_ws(websocket: WebSocket) -> None:
    token = websocket.query_params.get("token")
    lobby_id = websocket.query_params.get("lobby_id")
    if not token:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if not lobby_id:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        user_id = str(payload.get("sub") or "")
    except JWTError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if not user_id:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await ws_manager.connect_lobby(websocket, lobby_id=lobby_id, user_id=user_id)
    _cancel_lobby_ws_purge_schedule(lobby_id)
    db = Session(bind=engine)
    try:
        set_member_connection_state(db, user_id, "online")
        lobby = db.get(Lobby, lobby_id)
        if lobby is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        member_payload = _lobby_member_snapshot_payload(db, lobby)
        if member_payload is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await ws_manager.broadcast_lobby(
            lobby.id,
            {"type": "lobby_member_updated", "payload": member_payload},
        )
        templates = db.query(PredictionTemplate).filter(PredictionTemplate.is_active.is_(True)).all()
        await websocket.send_json(
            {
                "type": "predictions_published",
                "payload": {
                    "items": [
                        {"prediction_id": item.id, "title": item.title, "event_type": item.event_type}
                        for item in templates
                    ]
                },
            }
        )
        last_tick_sig: tuple[object, ...] | None = None
        while True:
            _ = await websocket.receive_text()
            set_member_connection_state(db, user_id, "online")
            computed = _sync_lobby_state_machine(db, lobby)
            if db.get(Lobby, lobby_id) is None:
                await websocket.close(code=status.WS_1000_NORMAL_CLOSURE)
                break
            tick_sig = (computed["countdown_left"], computed["ready_count"], lobby.status)
            if tick_sig != last_tick_sig:
                last_tick_sig = tick_sig
                await ws_manager.broadcast_lobby(
                    lobby.id,
                    {
                        "type": "countdown_tick",
                        "payload": {
                            "lobby_id": lobby.id,
                            "countdown_left": computed["countdown_left"],
                            "ready_count": computed["ready_count"],
                        },
                    },
                )
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(websocket)
        set_member_connection_state(db, user_id, "offline")
        lobby = db.get(Lobby, lobby_id)
        if lobby is not None:
            disconnect_payload = _lobby_member_snapshot_payload(db, lobby)
            if disconnect_payload is not None:
                await ws_manager.broadcast_lobby(
                    lobby.id,
                    {"type": "lobby_member_updated", "payload": disconnect_payload},
                )
        if ws_manager.lobby_websocket_count(lobby_id) == 0:
            _schedule_lobby_purge_if_still_empty(lobby_id)
        db.close()

