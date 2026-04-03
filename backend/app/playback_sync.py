"""Позиция встроенного плеера (секунды от начала VOD), приходит с фронта; пайплайн берёт кадр по ней."""

from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_states: dict[str, dict[str, float | str | bool | None]] = {}

STALE_SECONDS = 12.0
MAX_VIDEO_SEC = 60 * 60 * 12


def _get_state(lobby_id: str) -> dict[str, float | str | bool | None]:
    key = str(lobby_id or "default")
    row = _states.get(key)
    if row is None:
        row = {
            "position_sec": 0.0,
            "updated_monotonic": 0.0,
            "is_playing": True,
            "controller_key": None,
            "controller_updated_monotonic": 0.0,
        }
        _states[key] = row
    return row


def reset_playback_sync(lobby_id: str | None = None) -> None:
    with _lock:
        if lobby_id is None:
            _states.clear()
            return
        _states.pop(str(lobby_id), None)


def set_playback_position(
    position_sec: float,
    *,
    lobby_id: str = "default",
    user_id: str,
    client_id: str,
    is_playing: bool = True,
) -> bool:
    now = time.monotonic()
    incoming_key = f"{user_id}:{client_id}"
    with _lock:
        row = _get_state(lobby_id)
        # Last writer wins so any player can play/pause/seek; all tabs mirror via WS.
        row["controller_key"] = incoming_key
        row["controller_updated_monotonic"] = now
        row["position_sec"] = max(0.0, min(float(position_sec), MAX_VIDEO_SEC))
        row["is_playing"] = bool(is_playing)
        # Keep updates fresh; pipeline should read exactly player's frame.
        row["updated_monotonic"] = now
    return True


def get_playback_seek_seconds(tick: int, lobby_id: str = "default") -> float:
    """
    Секунда на шкале записи для ffmpeg -ss.
    Если недавно был sync с браузера — его значение; иначе запасной шаг по тику.
    """
    with _lock:
        row = _get_state(lobby_id)
        updated = float(row["updated_monotonic"] or 0.0)
        pos = float(row["position_sec"] or 0.0)
        if updated > 0.0 and (time.monotonic() - updated) <= STALE_SECONDS:
            return pos
        # Freeze at last known player position (avoid sudden 0.0 jumps).
        if updated > 0.0:
            return pos
    # No sync ever received (first startup): use deterministic fallback.
    return float((max(1, tick) % 720) * 5)


def has_playback_sync(lobby_id: str = "default") -> bool:
    """True if at least one position sync from client was received."""
    with _lock:
        row = _get_state(lobby_id)
        return float(row["updated_monotonic"] or 0.0) > 0.0


def get_latest_playback_position(lobby_id: str = "default") -> float | None:
    """Latest client-synced playback position, or None if never synced."""
    with _lock:
        row = _get_state(lobby_id)
        if float(row["updated_monotonic"] or 0.0) <= 0.0:
            return None
        return float(row["position_sec"] or 0.0)


def get_playback_is_playing(lobby_id: str = "default") -> bool:
    with _lock:
        row = _get_state(lobby_id)
        return bool(row["is_playing"])
