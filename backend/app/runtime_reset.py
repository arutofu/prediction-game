"""
Сброс кэшей и сессионного состояния при каждом старте процесса сервера
(новый worker после остановки / uvicorn --reload).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from sqlalchemy.orm import Session

from .playback_sync import reset_playback_sync

# Чтобы не тянуть тяжёлые модули на уровне импорта файла — лениво внутри функции.


def _clear_app_pycache() -> None:
    app_dir = Path(__file__).resolve().parent
    pyc = app_dir / "__pycache__"
    if pyc.is_dir():
        shutil.rmtree(pyc, ignore_errors=True)


def apply_startup_runtime_reset(db: Session) -> None:
    _clear_app_pycache()

    from .event_pipeline import reset_startup_pipeline_state
    from .prediction_feed import reset_prediction_feed
    from .cv_hud_reader import get_dota2_hud_reader
    from .services import (
        clear_duration_cache,
        clear_frame_extract_hint,
        get_or_create_lobby,
    )
    from .stream_log import reset_stream_log

    reset_stream_log()
    reset_prediction_feed()
    reset_playback_sync()
    clear_duration_cache()
    clear_frame_extract_hint()
    reader = get_dota2_hud_reader()
    reader.reset_templates()
    learning_root = Path(__file__).resolve().parent.parent.parent / "learning"
    try:
        reader.preload_templates_from_learning(learning_root)
    except Exception:
        # Не блокировать запуск приложения из‑за ошибок в обучающих скриншотах.
        pass
    finally:
        reader.close_video()
    reset_startup_pipeline_state()

    keep_lobby = os.getenv("AI_GAME_KEEP_LOBBY_SESSION", "").strip().lower() in ("1", "true", "yes")
    lobby = get_or_create_lobby(db)
    if not keep_lobby:
        lobby.current_video_url = None
        lobby.status = "idle"
        lobby.current_discipline = None
        lobby.active_users_count = 0
        db.commit()
