"""Server-side ring buffer of discipline/stream messages for clients that missed WebSocket delivery."""

from collections import deque
from datetime import datetime, timezone
import itertools

_stream_seq = itertools.count(1)
stream_event_log: deque[dict] = deque(maxlen=400)


def reset_stream_log() -> None:
    """Сброс буфера лога (при новом процессе сервера)."""
    global stream_event_log, _stream_seq
    stream_event_log.clear()
    _stream_seq = itertools.count(1)


_STREAM_TYPES = frozenset(
    {
        "event_detected",
        "discipline_detected",
        "discipline_detection_failed",
        "pipeline_error",
        "pipeline_started",
        "pipeline_hud_tick",
        "pipeline_tick_debug",
    }
)


def _format_line(msg_type: str, payload: dict) -> str:
    if msg_type == "discipline_detected":
        d = payload.get("discipline", "?")
        c = payload.get("confidence", "?")
        return f"Дисциплина определена: {d} (уверенность: {c})"
    if msg_type == "discipline_detection_failed":
        return f"Дисциплина не определена: {payload.get('reason', 'неизвестно')}"
    if msg_type == "event_detected":
        src = "симуляция" if payload.get("source") == "simulate" else "поток"
        et = payload.get("event_type", "?")
        gt = payload.get("game_time_sec")
        if gt is None:
            gt = payload.get("video_time_sec", 0)
        try:
            gti = int(gt)
        except (TypeError, ValueError):
            gti = 0
        mm = gti // 60
        ss = gti % 60
        return f"Событие ({src}): {et} @ игровое {mm}:{ss:02d} ({gti} с)"
    if msg_type == "pipeline_error":
        return f"Пайплайн: {payload.get('reason', 'ошибка')}"
    if msg_type == "pipeline_started":
        return f"Пайплайн детекции запущен ({payload.get('discipline', '?')})"
    if msg_type == "pipeline_hud_tick":
        return str(payload.get("line") or "HUD: нет данных")
    if msg_type == "pipeline_tick_debug":
        line = str(payload.get("line") or "tick_debug")
        if "playback_paused" in line:
            return ""
        return line
    return msg_type


def record_stream_event(message: dict) -> None:
    t = message.get("type")
    if t not in _STREAM_TYPES:
        return
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    line = _format_line(str(t), payload)
    if not str(line).strip():
        return
    stream_event_log.append(
        {
            "seq": next(_stream_seq),
            "at": datetime.now(timezone.utc).isoformat(),
            "type": t,
            "line": line,
            "payload": payload,
        }
    )


def get_stream_log_items(limit: int = 120) -> list[dict]:
    items = list(stream_event_log)
    if limit < len(items):
        items = items[-limit:]
    return list(reversed(items))
