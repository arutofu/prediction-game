"""
Завершение дочерних ffmpeg/ffprobe при остановке backend (на Windows без этого процессы часто остаются сиротами).
"""

from __future__ import annotations

import atexit
import os
import time

_installed = False


def terminate_media_children() -> None:
    try:
        import psutil
    except ImportError:
        return
    try:
        me = psutil.Process(os.getpid())
    except psutil.Error:
        return
    for child in me.children(recursive=True):
        try:
            name = (child.name() or "").lower()
            if "ffmpeg" not in name and "ffprobe" not in name:
                continue
            child.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    time.sleep(0.3)
    for child in me.children(recursive=True):
        try:
            name = (child.name() or "").lower()
            if "ffmpeg" not in name and "ffprobe" not in name:
                continue
            if child.is_running():
                child.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def install_process_cleanup() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    atexit.register(terminate_media_children)
