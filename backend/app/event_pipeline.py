import asyncio
import hashlib
import os
import json
import time
from dataclasses import dataclass, field
from typing import Any

from langgraph.graph import END, StateGraph

from .db import SessionLocal
from .prediction_feed import apply_scoring_to_feed
from .playback_sync import (
    get_playback_is_playing,
    get_playback_seek_seconds,
    has_playback_sync,
    reset_playback_sync,
)
from .cv_hud_reader import get_dota2_hud_reader
from .services import (
    build_leaderboard,
    consume_last_frame_extract_hint,
    detect_events_from_frame_with_ollama,
    extract_frame_from_page_video,
    extract_video_info,
    normalize_and_filter_changes,
    register_detected_event_and_score,
    resolve_local_media_file,
)
from .ws import ws_manager

_last_ollama_error_broadcast: float = 0.0
_last_frame_error_broadcast: float = 0.0


def _int_hud(v: object) -> int | None:
    if v is None:
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _safe_int(v: object) -> int | None:
    """Like _int_hud but tolerates None and non-numeric values."""
    return _int_hud(v)


def build_pipeline_hud_line(
    discipline: str, state: dict[str, Any], tick: int, playback_seek_sec: float | None = None
) -> str:
    """Compact HUD line for logs/debug stream."""
    if discipline == "dota2":
        sr = _int_hud(state.get("score_radiant"))
        sd = _int_hud(state.get("score_dire"))
        gc = _int_hud(state.get("game_clock_sec"))
        # score/time recognition is intentionally disabled now; keep logs concise.
        if (sr is None or sr < 0) and (sd is None or sd < 0) and (gc is None or gc < 0):
            suffix = f"; sync~{playback_seek_sec:.1f}s" if playback_seek_sec is not None else ""
            return f"HUD (tick {tick}): score/time detection disabled{suffix}"
        parts: list[str] = []
        if sr is not None and sd is not None:
            parts.append(f"score Radiant {sr} : {sd} Dire")
        else:
            parts.append("score unreadable")
        if gc is not None and gc >= 0:
            mm, ss = gc // 60, gc % 60
            parts.append(f"clock {mm}:{ss:02d} ({gc}s)")
        else:
            parts.append("clock unreadable")
        suffix = f"; sync~{playback_seek_sec:.1f}s" if playback_seek_sec is not None else ""
        return f"HUD (tick {tick}): " + "; ".join(parts) + suffix
    if discipline == "football":
        sl = _int_hud(state.get("score_left"))
        sr = _int_hud(state.get("score_right"))
        mc = _int_hud(state.get("match_clock_sec"))
        parts = []
        if sl is not None and sr is not None:
            parts.append(f"score {sl} : {sr}")
        else:
            parts.append("score unreadable")
        if mc is not None and mc >= 0:
            mm, ss = mc // 60, mc % 60
            parts.append(f"clock {mm}:{ss:02d} ({mc}s)")
        else:
            parts.append("clock unreadable")
        suffix = f"; sync~{playback_seek_sec:.1f}s" if playback_seek_sec is not None else ""
        return f"HUD (tick {tick}): " + "; ".join(parts) + suffix
    suffix = f"; sync~{playback_seek_sec:.1f}s" if playback_seek_sec is not None else ""
    return f"HUD (tick {tick}): discipline {discipline}, no HUD mapping{suffix}"


@dataclass
class PipelineContext:
    page_video_url: str
    discipline: str
    previous_state: dict[str, Any] = field(default_factory=dict)
    tick: int = 0
    frame_bytes: bytes | None = None
    frame_np: Any | None = None
    changes: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    playback_seek_sec: float = 0.0
    previous_playback_seek_sec: float = 0.0


class EventPipelineManager:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        # 4 ticks/sec by default for faster killfeed tracking (configurable).
        try:
            loop_sec = float(os.getenv("AI_GAME_TICK_INTERVAL_SEC", "0.25"))
        except ValueError:
            loop_sec = 0.25
        self._loop_interval_sec = max(0.25, min(15.0, loop_sec))
        self._active_video_url: str | None = None
        self._recent_event_keys: set[tuple[str, int]] = set()
        # Dota2 match timer calibration: game_clock_sec grows roughly linearly with playback seek.
        self._clock_base_game_sec: int | None = None
        self._clock_base_seek_sec: float | None = None
        self._clock_rate: float = 1.0  # game seconds per real video second

        # Debug: detect "OCR stuck" where timer read stays constant
        # even when playback seek changes.
        self._last_timer_ocr_sec: int | None = None
        self._last_timer_ocr_seek: float | None = None
        self._timer_stuck_count: int = 0
        self._last_timer_final_sec: int | None = None
        self._last_timer_final_seek: float | None = None
        # Dota2 kill confirmation state: prevent false positives from one noisy OCR tick.
        self._kill_candidate_count: int = 0
        self._kill_candidate_target_r: int | None = None
        self._kill_candidate_target_d: int | None = None
        self._kill_candidate_game_sec: int = -1
        self._kill_candidate_tick: int = 0
        self._kill_candidate_feed_score: float = 0.0
        self._kill_feed_ocr_enabled: bool = str(os.getenv("AI_GAME_DOTA2_KILL_FEED_OCR", "0")).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        try:
            self._kill_feed_ocr_every_n = max(1, int(os.getenv("AI_GAME_DOTA2_KILL_FEED_EVERY_N_TICK", "4")))
        except ValueError:
            self._kill_feed_ocr_every_n = 4
        self._kill_track_next_id: int = 1
        self._kill_tracks: dict[int, dict[str, Any]] = {}
        self._kill_seen_hashes: dict[str, int] = {}
        self._kill_track_ttl_ticks: int = 8
        self._prev_slot_hashes: dict[int, str] = {}
        self._last_kill_emit_seek_sec: float = -1.0
        self._last_tick_seek_sec: float = -1.0
        # Alternative kill detection mode: change in score counter areas (no OCR digits).
        self._counter_prev_left_hash: int | None = None
        self._counter_prev_right_hash: int | None = None
        self._counter_prev_left_mask_hash: int | None = None
        self._counter_prev_right_mask_hash: int | None = None
        self._counter_prev_left_col_profile: list[int] | None = None
        self._counter_prev_left_row_profile: list[int] | None = None
        self._counter_prev_right_col_profile: list[int] | None = None
        self._counter_prev_right_row_profile: list[int] | None = None
        self._counter_prev_left_confirm_hash: int | None = None
        self._counter_prev_right_confirm_hash: int | None = None
        self._counter_prev_left_score_white_ratio: float = 0.0
        self._counter_prev_right_score_white_ratio: float = 0.0
        self._counter_prev_left_score_white_cc: int = 0
        self._counter_prev_right_score_white_cc: int = 0
        self._counter_left_latched: bool = False
        self._counter_right_latched: bool = False
        self._counter_last_emit_seek_sec: float = -1.0
        self._counter_pending_left: int = 0
        self._counter_pending_right: int = 0
        # Score-only: while dmax stays high for many frames (digit anim / noise), emit once until it drops.
        self._counter_score_episode_hot: bool = False
        # Score-only temporal voting (2-of-recent frames) to suppress one-frame jitter.
        self._counter_score_left_votes: int = 0
        self._counter_score_right_votes: int = 0
        self._counter_score_last_side: str = ""
        self._counter_score_last_side_seek: float = -999.0
        self._counter_score_last_seek_by_side: dict[str, float] = {"left": -999.0, "right": -999.0}
        self._counter_score_last_emit_any_seek: float = -999.0
        # Candidate->peak confirmation buffer to align event timestamp with strongest score transition.
        self._counter_score_peak_pending: dict[str, dict[str, float]] = {}
        try:
            self._counter_score_hot_timeout_sec: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_HOT_TIMEOUT_SEC", "0.80")
            )
        except ValueError:
            self._counter_score_hot_timeout_sec = 1.20
        self._counter_score_hot_timeout_sec = max(0.20, min(5.0, self._counter_score_hot_timeout_sec))
        try:
            self._counter_score_same_side_min_gap_sec: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_SAME_SIDE_MIN_GAP_SEC", "0.45")
            )
        except ValueError:
            self._counter_score_same_side_min_gap_sec = 1.10
        self._counter_score_same_side_min_gap_sec = max(0.0, min(3.0, self._counter_score_same_side_min_gap_sec))
        try:
            self._counter_score_min_gap_any_sec: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_MIN_GAP_ANY_SEC", "0.60")
            )
        except ValueError:
            self._counter_score_min_gap_any_sec = 1.10
        self._counter_score_min_gap_any_sec = max(0.0, min(3.0, self._counter_score_min_gap_any_sec))
        try:
            self._counter_score_peak_confirm_sec: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_PEAK_CONFIRM_SEC", "0.35")
            )
        except ValueError:
            self._counter_score_peak_confirm_sec = 0.60
        self._counter_score_peak_confirm_sec = max(0.20, min(2.0, self._counter_score_peak_confirm_sec))
        try:
            self._counter_score_peak_window_sec: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_PEAK_WINDOW_SEC", "1.00")
            )
        except ValueError:
            self._counter_score_peak_window_sec = 1.40
        self._counter_score_peak_window_sec = max(0.40, min(4.0, self._counter_score_peak_window_sec))
        try:
            self._counter_score_warmup_sec: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_WARMUP_SEC", "6.00")
            )
        except ValueError:
            self._counter_score_warmup_sec = 5.00
        self._counter_score_warmup_sec = max(0.0, min(20.0, self._counter_score_warmup_sec))
        try:
            self._counter_score_noise_alpha: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_NOISE_ALPHA", "0.06")
            )
        except ValueError:
            self._counter_score_noise_alpha = 0.06
        self._counter_score_noise_alpha = max(0.01, min(0.5, self._counter_score_noise_alpha))
        try:
            self._counter_score_second_factor_hamming: int = int(
                os.getenv("AI_GAME_DOTA2_SCORE_SECOND_FACTOR_HAMMING", "4")
            )
        except ValueError:
            self._counter_score_second_factor_hamming = 4
        self._counter_score_second_factor_hamming = max(1, min(32, self._counter_score_second_factor_hamming))
        try:
            self._counter_score_second_factor_profile: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_SECOND_FACTOR_PROFILE", "0.85")
            )
        except ValueError:
            self._counter_score_second_factor_profile = 0.85
        self._counter_score_second_factor_profile = max(0.1, min(8.0, self._counter_score_second_factor_profile))
        try:
            self._counter_score_digit_verify_enabled: bool = bool(
                int(os.getenv("AI_GAME_DOTA2_SCORE_DIGIT_VERIFY_ENABLED", "1"))
            )
        except ValueError:
            self._counter_score_digit_verify_enabled = True
        try:
            self._counter_score_digit_verify_max_score: float = float(
                os.getenv("AI_GAME_DOTA2_SCORE_DIGIT_VERIFY_MAX_SCORE", "10.6")
            )
        except ValueError:
            self._counter_score_digit_verify_max_score = 10.6
        self._counter_score_digit_verify_max_score = max(6.0, min(24.0, self._counter_score_digit_verify_max_score))
        self._counter_score_noise_floor: dict[str, float] = {"left": 0.0, "right": 0.0}
        self._counter_score_recent_emits: list[dict[str, float | str]] = []
        # Per kills_left_* / kills_right_* slot: palette 0->1 edge, re-arm when pattern clears.
        self._kills_palette_armed: dict[str, bool] = {}
        self._last_bottom_insert_emit_seek_sec: float = -999.0
        # Dota2 voted gate: rising-edge + episode dedup (same anchor / min seek gap).
        self._dota2_emit_gate_prev: bool = False
        self._dota2_kill_last_emit_seek: float = -999.0
        self._dota2_kill_last_emit_anchor: str = ""
        try:
            self._dota2_kill_min_interval_seek: float = float(
                os.getenv("AI_GAME_DOTA2_KILL_MIN_INTERVAL_SEEK", "0.85")
            )
        except ValueError:
            self._dota2_kill_min_interval_seek = 0.85
        self._dota2_kill_min_interval_seek = max(0.15, min(3.0, self._dota2_kill_min_interval_seek))

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, video_url: str, discipline: str) -> bool:
        if self.is_running() and self._active_video_url == video_url:
            return True
        await self.stop()
        info = extract_video_info(video_url)
        if not isinstance(info, dict) or not info.get("id"):
            await ws_manager.broadcast(
                {"type": "pipeline_error", "payload": {"reason": "video_info_not_available (yt-dlp)"}}
            )
            return False
        self._stop_event = asyncio.Event()
        self._active_video_url = video_url
        self._recent_event_keys = set()
        self._task = asyncio.create_task(
            self._run(PipelineContext(page_video_url=video_url, discipline=discipline))
        )
        return True

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._stop_event.set()
            await self._task
        self._task = None
        self._active_video_url = None
        reset_playback_sync()
        get_dota2_hud_reader().close_video()
        self._clock_base_game_sec = None
        self._clock_base_seek_sec = None
        self._clock_rate = 1.0
        self._reset_kill_candidate()
        self._reset_kill_tracks()

    def _reset_kill_candidate(self) -> None:
        self._kill_candidate_count = 0
        self._kill_candidate_target_r = None
        self._kill_candidate_target_d = None
        self._kill_candidate_game_sec = -1
        self._kill_candidate_tick = 0
        self._kill_candidate_feed_score = 0.0

    def _reset_kill_tracks(self) -> None:
        self._kill_track_next_id = 1
        self._kill_tracks = {}
        self._kill_seen_hashes = {}
        self._prev_slot_hashes = {}
        self._last_kill_emit_seek_sec = -1.0
        self._last_tick_seek_sec = -1.0
        self._counter_prev_left_hash = None
        self._counter_prev_right_hash = None
        self._counter_prev_left_mask_hash = None
        self._counter_prev_right_mask_hash = None
        self._counter_prev_left_col_profile = None
        self._counter_prev_left_row_profile = None
        self._counter_prev_right_col_profile = None
        self._counter_prev_right_row_profile = None
        self._counter_prev_left_confirm_hash = None
        self._counter_prev_right_confirm_hash = None
        self._counter_prev_left_score_white_ratio = 0.0
        self._counter_prev_right_score_white_ratio = 0.0
        self._counter_prev_left_score_white_cc = 0
        self._counter_prev_right_score_white_cc = 0
        self._counter_left_latched = False
        self._counter_right_latched = False
        self._counter_last_emit_seek_sec = -1.0
        self._counter_pending_left = 0
        self._counter_pending_right = 0
        self._counter_score_episode_hot = False
        self._counter_score_left_votes = 0
        self._counter_score_right_votes = 0
        self._counter_score_last_side = ""
        self._counter_score_last_side_seek = -999.0
        self._counter_score_last_seek_by_side = {"left": -999.0, "right": -999.0}
        self._counter_score_last_emit_any_seek = -999.0
        self._counter_score_peak_pending = {}
        self._counter_score_noise_floor = {"left": 0.0, "right": 0.0}
        self._counter_score_recent_emits = []
        self._counter_score_last_side = ""
        self._counter_score_last_side_seek = -999.0
        self._kills_palette_armed.clear()
        self._last_bottom_insert_emit_seek_sec = -999.0
        self._dota2_emit_gate_prev = False
        self._dota2_kill_last_emit_seek = -999.0
        self._dota2_kill_last_emit_anchor = ""

    @staticmethod
    def _dota2_kill_anchor_from_feed(feed_lines: list[Any], seek_now_v: float) -> str:
        """Stable id for the current bottom killfeed row; falls back to coarse seek bucket."""
        bottom_h = ""
        any_h = ""
        for line in feed_lines:
            if not isinstance(line, dict):
                continue
            h = str(line.get("hash") or "")
            if not h:
                continue
            if any_h == "":
                any_h = h
            si = line.get("slot_idx")
            try:
                if si is not None and int(si) == 0:
                    bottom_h = h
                    break
            except (TypeError, ValueError):
                continue
        if bottom_h:
            return f"h:{bottom_h[:24]}"
        if any_h:
            return f"h:{any_h[:24]}"
        b = max(0.25, round(float(seek_now_v) * 4.0) / 4.0)
        return f"sk:{b:.2f}"

    def _kills_palette_edge_changes(
        self, zone_active: dict[str, bool], seek_v: float
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        ts = int(max(0.0, seek_v))

        def _sort_key(k: str) -> tuple[int, str]:
            s = str(k)
            side = 0 if "kills_left" in s else 1
            return (side, s)

        for key in sorted(zone_active.keys(), key=_sort_key):
            active = bool(zone_active.get(key))
            if key not in self._kills_palette_armed:
                self._kills_palette_armed[key] = True
            if not active:
                self._kills_palette_armed[key] = True
            elif self._kills_palette_armed[key]:
                side = "left" if "kills_left" in str(key) else "right"
                out.append(
                    {
                        "event_type": "kill",
                        "confidence": 0.88,
                        "description": f"kills_palette {key}",
                        "game_clock_sec": -1,
                        "video_time_sec": ts,
                        "side": side,
                        "palette_zone": key,
                    }
                )
                self._kills_palette_armed[key] = False
        return out

    @staticmethod
    def _hamming64(a: int, b: int) -> int:
        try:
            return int((int(a) ^ int(b)).bit_count())
        except Exception:
            return 0

    @staticmethod
    def _profile_delta(prev: Any, curr: Any) -> float:
        try:
            if not isinstance(prev, list) or not isinstance(curr, list) or len(prev) != len(curr) or not prev:
                return 0.0
            dif = [abs(int(a) - int(b)) for a, b in zip(prev, curr)]
            return float(sum(dif)) / float(len(dif))
        except Exception:
            return 0.0

    @staticmethod
    def _read_score_side_fast(frame_np, side: str) -> int | None:
        try:
            reader = get_dota2_hud_reader()
            patches = reader._extract_score_digits(frame_np, side=side)
            if not patches:
                return None
            val = reader._classify_score_mlp(patches) if getattr(reader, "_mlp_enabled", False) else None
            if val is None:
                val = reader._classify_score(patches)
            if val is None:
                return None
            return int(val)
        except Exception:
            return None

    def _build_kill_changes_from_counter_regions(
        self,
        frame_np,
        tick: int,
        playback_seek_sec: float,
        killfeed_lines_count: int,
        kills_badges_enabled: bool = True,
    ) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
        changes: list[dict[str, Any]] = []
        score_value_cache: dict[str, int] = {}
        sig = get_dota2_hud_reader().kill_counter_change_signal(frame_np)
        if not bool(sig.get("ok")):
            return [], "kills counter_regions_unavailable", {"ok": False}

        lh = int(sig.get("left_hash", -1))
        rh = int(sig.get("right_hash", -1))
        lmh = int(sig.get("left_mask_hash", -1))
        rmh = int(sig.get("right_mask_hash", -1))
        lmr = float(sig.get("left_mask_ratio", 0.0) or 0.0)
        rmr = float(sig.get("right_mask_ratio", 0.0) or 0.0)
        lmc = int(sig.get("left_mask_count", 0) or 0)
        rmc = int(sig.get("right_mask_count", 0) or 0)
        lcp = list(sig.get("left_col_profile") or [])
        lrp = list(sig.get("left_row_profile") or [])
        rcp = list(sig.get("right_col_profile") or [])
        rrp = list(sig.get("right_row_profile") or [])
        lch = int(sig.get("left_confirm_hash", -1))
        rch = int(sig.get("right_confirm_hash", -1))
        l_score_white = float(sig.get("left_score_white_ratio", 0.0) or 0.0)
        r_score_white = float(sig.get("right_score_white_ratio", 0.0) or 0.0)
        l_score_near_white = float(sig.get("left_score_near_white_ratio", l_score_white) or l_score_white)
        r_score_near_white = float(sig.get("right_score_near_white_ratio", r_score_white) or r_score_white)
        l_score_white_cc = int(sig.get("left_score_white_cc", 0) or 0)
        r_score_white_cc = int(sig.get("right_score_white_cc", 0) or 0)
        if lh < 0 or rh < 0:
            return [], "kills counter_hash_invalid", {"ok": False}

        # Initialize baseline on first tick.
        if (
            self._counter_prev_left_hash is None
            or self._counter_prev_right_hash is None
            or self._counter_prev_left_mask_hash is None
            or self._counter_prev_right_mask_hash is None
            or self._counter_prev_left_col_profile is None
            or self._counter_prev_left_row_profile is None
            or self._counter_prev_right_col_profile is None
            or self._counter_prev_right_row_profile is None
            or self._counter_prev_left_confirm_hash is None
            or self._counter_prev_right_confirm_hash is None
        ):
            self._counter_prev_left_hash = lh
            self._counter_prev_right_hash = rh
            self._counter_prev_left_mask_hash = lmh
            self._counter_prev_right_mask_hash = rmh
            self._counter_prev_left_col_profile = list(lcp)
            self._counter_prev_left_row_profile = list(lrp)
            self._counter_prev_right_col_profile = list(rcp)
            self._counter_prev_right_row_profile = list(rrp)
            self._counter_prev_left_confirm_hash = lch
            self._counter_prev_right_confirm_hash = rch
            self._counter_prev_left_score_white_ratio = float(l_score_white)
            self._counter_prev_right_score_white_ratio = float(r_score_white)
            self._counter_prev_left_score_white_cc = int(l_score_white_cc)
            self._counter_prev_right_score_white_cc = int(r_score_white_cc)
            self._counter_pending_left = 0
            self._counter_pending_right = 0
            return [], "kills counter_baseline", {"ok": True, "baseline": True}

        dl = self._hamming64(self._counter_prev_left_hash, lh)
        dr = self._hamming64(self._counter_prev_right_hash, rh)
        dml = self._hamming64(self._counter_prev_left_mask_hash, lmh) if lmh >= 0 else 0
        dmr = self._hamming64(self._counter_prev_right_mask_hash, rmh) if rmh >= 0 else 0
        dmax = max(dl, dr)
        dmmax = max(dml, dmr)
        dpx_l = self._profile_delta(self._counter_prev_left_col_profile, lcp)
        dpy_l = self._profile_delta(self._counter_prev_left_row_profile, lrp)
        dpx_r = self._profile_delta(self._counter_prev_right_col_profile, rcp)
        dpy_r = self._profile_delta(self._counter_prev_right_row_profile, rrp)
        dp_l = dpx_l + dpy_l
        dp_r = dpx_r + dpy_r
        dpmax = max(dp_l, dp_r)
        dcl = self._hamming64(self._counter_prev_left_confirm_hash, lch)
        dcr = self._hamming64(self._counter_prev_right_confirm_hash, rch)
        confirm_any = bool(sig.get("confirm_any"))
        confirm_left = bool(sig.get("confirm_left"))
        confirm_right = bool(sig.get("confirm_right"))
        l_black = float(sig.get("left_black_ratio", 0.0) or 0.0)
        l_white = float(sig.get("left_white_ratio", 0.0) or 0.0)
        r_black = float(sig.get("right_black_ratio", 0.0) or 0.0)
        r_white = float(sig.get("right_white_ratio", 0.0) or 0.0)
        dsw_l = abs(float(l_score_white) - float(self._counter_prev_left_score_white_ratio))
        dsw_r = abs(float(r_score_white) - float(self._counter_prev_right_score_white_ratio))
        dsnw_l = abs(float(l_score_near_white) - float(self._counter_prev_left_score_white_ratio))
        dsnw_r = abs(float(r_score_near_white) - float(self._counter_prev_right_score_white_ratio))
        dswcc_l = abs(int(l_score_white_cc) - int(self._counter_prev_left_score_white_cc))
        dswcc_r = abs(int(r_score_white_cc) - int(self._counter_prev_right_score_white_cc))
        seek_now = float(playback_seek_sec or 0.0)
        seek_jump = abs(seek_now - float(self._last_tick_seek_sec)) if self._last_tick_seek_sec >= 0 else 999.0
        # Prevent repeated emits when paused around same seek.
        paused_like = self._counter_last_emit_seek_sec >= 0 and abs(seek_now - self._counter_last_emit_seek_sec) < 0.15

        # Release latches when per-side confirm visual is gone.
        if not confirm_left:
            self._counter_left_latched = False
        if not confirm_right:
            self._counter_right_latched = False

        # Primary score-change threshold with soft fallback for weak updates.
        # Slightly relaxed to improve recall on subtle score transitions.
        score_changed = dmax >= 8
        killfeed_present = int(killfeed_lines_count) > 0
        left_strong = dcl >= 6
        right_strong = dcr >= 6
        left_weak = dcl >= 4 and confirm_left
        right_weak = dcr >= 4 and confirm_right

        # Accumulate weak per-side changes for 2 ticks to increase recall.
        if left_weak:
            self._counter_pending_left = min(3, int(self._counter_pending_left) + 1)
        else:
            self._counter_pending_left = 0
        if right_weak:
            self._counter_pending_right = min(3, int(self._counter_pending_right) + 1)
        else:
            self._counter_pending_right = 0

        left_changed = bool(left_strong or self._counter_pending_left >= 2)
        right_changed = bool(right_strong or self._counter_pending_right >= 2)
        left_ready = confirm_left and left_changed and not self._counter_left_latched
        right_ready = confirm_right and right_changed and not self._counter_right_latched

        # Fallback for frames where killfeed segmentation is unstable:
        # if per-side confirmation is strong enough, allow emit without killfeed lines.
        side_ready_any = bool(left_ready or right_ready)
        allow_without_kf = bool(side_ready_any and confirm_any and dmax >= 6)

        if not kills_badges_enabled:
            # Score ROI hash only (score_left/right); no kills_left/right badge confirmation.
            # Combine two signals:
            # - gray ahash delta (dmax)
            # - binary digit-mask hash delta (dmmax)
            # This suppresses glow/background jitter while preserving true digit transitions.
            left_valid = bool(lmc >= 3 and lmr >= 0.0040)
            right_valid = bool(rmc >= 3 and rmr >= 0.0040)
            if left_valid and not paused_like:
                alpha = float(self._counter_score_noise_alpha)
                self._counter_score_noise_floor["left"] = (
                    (1.0 - alpha) * float(self._counter_score_noise_floor["left"]) + alpha * float(dml)
                )
            if right_valid and not paused_like:
                alpha = float(self._counter_score_noise_alpha)
                self._counter_score_noise_floor["right"] = (
                    (1.0 - alpha) * float(self._counter_score_noise_floor["right"]) + alpha * float(dmr)
                )
            left_dm_gate = max(5.0, 4.5 + 0.80 * float(self._counter_score_noise_floor["left"]))
            right_dm_gate = max(5.0, 4.5 + 0.80 * float(self._counter_score_noise_floor["right"]))
            left_dp_gate = 0.72 if left_dm_gate <= 6.0 else 0.84
            right_dp_gate = 0.72 if right_dm_gate <= 6.0 else 0.84

            left_raw = bool(
                left_valid
                and (
                    (dml >= left_dm_gate and dp_l >= left_dp_gate)
                    or (dl >= 7 and dml >= max(2.0, left_dm_gate - 3.0) and dp_l >= left_dp_gate)
                    or (dml >= max(3.0, left_dm_gate - 2.5) and dp_l >= 1.20)
                )
            )
            right_raw = bool(
                right_valid
                and (
                    (dmr >= right_dm_gate and dp_r >= right_dp_gate)
                    or (dr >= 7 and dmr >= max(2.0, right_dm_gate - 3.0) and dp_r >= right_dp_gate)
                    or (dmr >= max(3.0, right_dm_gate - 2.5) and dp_r >= 1.20)
                )
            )

            # Tri-state update: do not penalize votes on no_data frames (invalid mask quality).
            if left_valid:
                if left_raw:
                    self._counter_score_left_votes = min(3, int(self._counter_score_left_votes) + 1)
                else:
                    self._counter_score_left_votes = max(0, int(self._counter_score_left_votes) - 1)
            if right_valid:
                if right_raw:
                    self._counter_score_right_votes = min(3, int(self._counter_score_right_votes) + 1)
                else:
                    self._counter_score_right_votes = max(0, int(self._counter_score_right_votes) - 1)

            left_voted = bool(left_raw and (dml >= 6 or dp_l >= 0.75 or self._counter_score_left_votes >= 2 or dsw_l >= 0.010))
            right_voted = bool(right_raw and (dmr >= 6 or dp_r >= 0.75 or self._counter_score_right_votes >= 2 or dsw_r >= 0.010))
            score_edge = bool(left_voted or right_voted)
            score_hot_timeout_rearm = bool(
                self._counter_score_episode_hot
                and self._counter_last_emit_seek_sec >= 0.0
                and (seek_now - float(self._counter_last_emit_seek_sec)) >= float(self._counter_score_hot_timeout_sec)
            )
            score_hot_strong_escape = bool(
                self._counter_score_episode_hot
                and self._counter_last_emit_seek_sec >= 0.0
                and (seek_now - float(self._counter_last_emit_seek_sec)) >= 0.60
                and dmmax >= 8
                and dpmax >= 0.80
            )
            if score_hot_timeout_rearm or score_hot_strong_escape:
                self._counter_score_episode_hot = False

            if (left_valid or right_valid) and dmax < 4 and dmmax < 2 and not left_raw and not right_raw:
                self._counter_score_episode_hot = False

            # Candidate -> peak confirm: align emit to strongest transition point.
            left_peak_score = float(dml) + 0.70 * float(dp_l) + 0.50 * float(self._counter_score_left_votes)
            right_peak_score = float(dmr) + 0.70 * float(dp_r) + 0.50 * float(self._counter_score_right_votes)
            allow_score_emit = bool(seek_now >= float(self._counter_score_warmup_sec))

            if score_edge and allow_score_emit and not paused_like and not self._counter_score_episode_hot:
                candidate_sides: list[str] = []
                if left_voted:
                    candidate_sides.append("left")
                if right_voted:
                    candidate_sides.append("right")
                for side in candidate_sides:
                    score_val = left_peak_score if side == "left" else right_peak_score
                    entry = dict(self._counter_score_peak_pending.get(side) or {})
                    if not entry:
                        side_mask_hash = lmh if side == "left" else rmh
                        side_gray_hash = lh if side == "left" else rh
                        side_profile = (lcp, lrp) if side == "left" else (rcp, rrp)
                        side_confirm_now = float(dcl if side == "left" else dcr)
                        start_score_val = score_value_cache.get(side)
                        if start_score_val is None:
                            sv = self._read_score_side_fast(frame_np, side)
                            if sv is not None:
                                score_value_cache[side] = int(sv)
                                start_score_val = int(sv)
                        self._counter_score_peak_pending[side] = {
                            "start_seek": float(seek_now),
                            "best_seek": float(seek_now),
                            "best_score": float(score_val),
                            "best_confirm": float(side_confirm_now),
                            "start_score": float(start_score_val) if start_score_val is not None else -1.0,
                            "peak_score": float(start_score_val) if start_score_val is not None else -1.0,
                            "last_seen_seek": float(seek_now),
                            "start_mask_hash": float(int(side_mask_hash)),
                            "start_gray_hash": float(int(side_gray_hash)),
                            "start_profile_delta": float(
                                self._profile_delta(
                                    self._counter_prev_left_col_profile if side == "left" else self._counter_prev_right_col_profile,
                                    side_profile[0],
                                )
                                + self._profile_delta(
                                    self._counter_prev_left_row_profile if side == "left" else self._counter_prev_right_row_profile,
                                    side_profile[1],
                                )
                            ),
                        }
                    else:
                        entry["last_seen_seek"] = float(seek_now)
                        side_confirm_now = float(dcl if side == "left" else dcr)
                        entry["best_confirm"] = max(float(entry.get("best_confirm", 0.0)), float(side_confirm_now))
                        if float(score_val) >= float(entry.get("best_score", -1.0)):
                            entry["best_score"] = float(score_val)
                            entry["best_seek"] = float(seek_now)
                        self._counter_score_peak_pending[side] = entry

            matured_sides: list[str] = []
            emit_candidates: list[dict[str, float | str]] = []
            for side, entry in list(self._counter_score_peak_pending.items()):
                start_seek = float(entry.get("start_seek", seek_now))
                best_seek = float(entry.get("best_seek", seek_now))
                best_score = float(entry.get("best_score", 0.0))
                last_seen_seek = float(entry.get("last_seen_seek", start_seek))
                age = float(seek_now - start_seek)
                idle = float(seek_now - last_seen_seek)
                side_now_voted = left_voted if side == "left" else right_voted
                side_now_raw = left_raw if side == "left" else right_raw
                side_confirm_now = float(dcl if side == "left" else dcr)
                best_confirm = float(entry.get("best_confirm", 0.0))
                if side_now_voted:
                    score_val = left_peak_score if side == "left" else right_peak_score
                    if score_val >= best_score:
                        best_score = float(score_val)
                        best_seek = float(seek_now)
                        pv = score_value_cache.get(side)
                        if pv is None:
                            sv = self._read_score_side_fast(frame_np, side)
                            if sv is not None:
                                score_value_cache[side] = int(sv)
                                pv = int(sv)
                        if pv is not None:
                            entry["peak_score"] = float(pv)
                    best_confirm = max(float(best_confirm), float(side_confirm_now))
                    entry["best_score"] = float(best_score)
                    entry["best_seek"] = float(best_seek)
                    entry["best_confirm"] = float(best_confirm)
                    entry["last_seen_seek"] = float(seek_now)
                    self._counter_score_peak_pending[side] = entry
                strong_instant = bool(
                    side == "right"
                    and seek_now >= 26.0
                    and best_score >= 18.0
                    and dmr >= 10
                )
                side_noise = float(self._counter_score_noise_floor.get(side, 0.0))
                dynamic_emit_gate = max(6.2, 5.6 + 0.85 * side_noise)
                should_emit_peak = bool(
                    (
                        age >= float(self._counter_score_peak_confirm_sec)
                        and (idle >= 0.30 or age >= float(self._counter_score_peak_window_sec))
                        and best_score >= dynamic_emit_gate
                    )
                    or strong_instant
                )
                if should_emit_peak:
                    # Root-cause guard: block stale pending emits that lost all current evidence.
                    support_now = bool(side_now_voted or side_now_raw or side_confirm_now >= 4.0)
                    if idle >= 0.30 and not support_now:
                        if not (best_confirm >= 5.0 and best_score >= (dynamic_emit_gate + 1.8)):
                            continue
                    matured_sides.append(side)
                    peak_span = max(0.0, float(best_seek - start_seek))
                    emit_seek = float(best_seek)
                    # If best peak is much later than candidate start, pull timestamp slightly earlier.
                    if peak_span > 1.00:
                        emit_seek = max(float(start_seek), float(best_seek - 1.20))
                    prev_side_seek = float(self._counter_score_last_seek_by_side.get(side, -999.0))
                    side_gap = float(emit_seek - prev_side_seek) if prev_side_seek >= 0.0 else 999.0
                    # Bridge split double-peak of the same side into midpoint event time.
                    if 2.0 <= side_gap <= 5.0:
                        emit_seek = float((emit_seek + prev_side_seek) * 0.5)
                        side_gap = float(emit_seek - prev_side_seek)
                    emit_seek = max(0.0, float(emit_seek - 0.30))
                    same_side_too_fast = bool(side_gap < float(self._counter_score_same_side_min_gap_sec))
                    any_too_fast = bool(
                        self._counter_score_last_emit_any_seek >= 0.0
                        and (emit_seek - float(self._counter_score_last_emit_any_seek)) < float(self._counter_score_min_gap_any_sec)
                    )
                    if same_side_too_fast or any_too_fast:
                        continue
                    side_mask_hash_now = int(lmh if side == "left" else rmh)
                    side_gray_hash_now = int(lh if side == "left" else rh)
                    side_col_prev = self._counter_prev_left_col_profile if side == "left" else self._counter_prev_right_col_profile
                    side_row_prev = self._counter_prev_left_row_profile if side == "left" else self._counter_prev_right_row_profile
                    side_col_now = lcp if side == "left" else rcp
                    side_row_now = lrp if side == "left" else rrp
                    start_mask_hash = int(entry.get("start_mask_hash", side_mask_hash_now))
                    start_gray_hash = int(entry.get("start_gray_hash", side_gray_hash_now))
                    mask_hamming = self._hamming64(start_mask_hash, side_mask_hash_now)
                    gray_hamming = self._hamming64(start_gray_hash, side_gray_hash_now)
                    profile_delta_now = float(self._profile_delta(side_col_prev, side_col_now) + self._profile_delta(side_row_prev, side_row_now))
                    white_delta = float(dsw_l if side == "left" else dsw_r)
                    near_white_delta = float(dsnw_l if side == "left" else dsnw_r)
                    white_cc_delta = int(dswcc_l if side == "left" else dswcc_r)
                    second_factor_ok = bool(
                        mask_hamming >= int(self._counter_score_second_factor_hamming)
                        or gray_hamming >= int(self._counter_score_second_factor_hamming + 2)
                        or profile_delta_now >= float(self._counter_score_second_factor_profile)
                        or white_delta >= 0.012
                        or (near_white_delta >= 0.016 and white_cc_delta >= 1)
                    )
                    if not second_factor_ok and best_score < (dynamic_emit_gate + 2.4):
                        continue
                    # Candidate-window semantic verifier (multi-point 2/3 vote): score should truly increment.
                    start_score = int(entry.get("start_score", -1.0))
                    peak_score = int(entry.get("peak_score", -1.0))
                    cur_score_val = score_value_cache.get(side)
                    if cur_score_val is None:
                        sv = self._read_score_side_fast(frame_np, side)
                        if sv is not None:
                            score_value_cache[side] = int(sv)
                            cur_score_val = int(sv)
                    vote_checks: list[bool] = []
                    if start_score >= 0 and peak_score >= 0:
                        vote_checks.append(int(peak_score) >= int(start_score + 1) and int(peak_score) <= int(start_score + 2))
                    if start_score >= 0 and cur_score_val is not None:
                        vote_checks.append(int(cur_score_val) >= int(start_score + 1) and int(cur_score_val) <= int(start_score + 2))
                    if peak_score >= 0 and cur_score_val is not None:
                        vote_checks.append(int(cur_score_val) >= int(peak_score) and int(cur_score_val) <= int(peak_score + 1))
                    votes_true = int(sum(1 for x in vote_checks if x))
                    votes_total = int(len(vote_checks))
                    digit_verified = bool(votes_total >= 2 and votes_true >= 2)
                    needs_digit_verify = bool(
                        self._counter_score_digit_verify_enabled
                        and best_score <= float(self._counter_score_digit_verify_max_score)
                        and votes_total >= 2
                    )
                    if needs_digit_verify and not digit_verified:
                        # Keep recall on very strong structural signals.
                        if not (best_score >= (dynamic_emit_gate + 3.1) and best_confirm >= 4.0):
                            continue
                    emit_candidates.append(
                        {
                            "side": side,
                            "emit_seek": float(emit_seek),
                            "best_seek": float(best_seek),
                            "best_score": float(best_score),
                            "peak_span": float(peak_span),
                            "mask_hamming": float(mask_hamming),
                            "gray_hamming": float(gray_hamming),
                            "profile_delta": float(profile_delta_now),
                            "white_delta": float(white_delta),
                            "near_white_delta": float(near_white_delta),
                            "white_cc_delta": float(white_cc_delta),
                            "digit_verified": float(1.0 if digit_verified else 0.0),
                            "digit_start": float(start_score),
                            "digit_peak": float(peak_score),
                            "digit_cur": float(cur_score_val) if cur_score_val is not None else -1.0,
                            "digit_votes": float(votes_true),
                            "digit_votes_total": float(votes_total),
                        }
                    )

            # Collapse near-synchronous burst candidates and keep only strongest one per side window.
            emit_candidates.sort(key=lambda x: float(x["emit_seek"]))
            collapsed: list[dict[str, float | str]] = []
            cluster_gap = 0.85
            for cand in emit_candidates:
                if not collapsed:
                    collapsed.append(cand)
                    continue
                prev = collapsed[-1]
                same_side_close = bool(
                    str(prev.get("side", "")) == str(cand.get("side", ""))
                    and abs(float(cand["emit_seek"]) - float(prev["emit_seek"])) <= cluster_gap
                )
                if same_side_close:
                    if float(cand["best_score"]) > float(prev["best_score"]):
                        collapsed[-1] = cand
                    continue
                collapsed.append(cand)

            # Cluster-level strict output: if two emits are almost simultaneous, keep strongest regardless of side.
            cluster_all: list[dict[str, float | str]] = []
            for cand in collapsed:
                if not cluster_all:
                    cluster_all.append(cand)
                    continue
                prev = cluster_all[-1]
                if abs(float(cand["emit_seek"]) - float(prev["emit_seek"])) <= 0.45:
                    if float(cand["best_score"]) > float(prev["best_score"]):
                        cluster_all[-1] = cand
                    continue
                cluster_all.append(cand)

            recent_density = len([x for x in self._counter_score_recent_emits if (seek_now - float(x.get("seek", -999.0))) <= 12.0])
            for cand in cluster_all:
                side = str(cand["side"])
                emit_seek = float(cand["emit_seek"])
                peak_span = float(cand["peak_span"])
                best_seek = float(cand["best_seek"])
                best_score = float(cand["best_score"])
                side_confirm_delta = float(dcl if side == "left" else dcr)
                # Adaptive temporal classifier (rule-based): tighten requirements in bursty windows.
                if recent_density >= 5 and best_score < 10.0 and float(cand["profile_delta"]) < 0.95:
                    continue
                if recent_density >= 7 and best_score < 10.8:
                    continue
                # Extra cheap second-factor: confirm-hash delta should support weak peaks.
                if (
                    side_confirm_delta < 2.0
                    and best_score < 11.4
                    and float(cand["profile_delta"]) < 1.20
                    and float(cand.get("white_delta", 0.0)) < 0.010
                    and float(cand.get("near_white_delta", 0.0)) < 0.014
                ):
                    continue
                if (
                    best_score < 12.0
                    and float(cand["profile_delta"]) < 1.00
                    and float(cand.get("white_delta", 0.0)) < 0.007
                    and float(cand.get("near_white_delta", 0.0)) < 0.011
                    and float(cand.get("mask_hamming", 0.0)) < 5.0
                ):
                    continue
                changes.append(
                    {
                        "event_type": "kill",
                        "confidence": 0.84,
                        "description": (
                            f"score_hash_only side={side} dl={dl} dr={dr} dml={dml} dmr={dmr} dcl={dcl} dcr={dcr} "
                            f"mr={lmr:.4f}/{rmr:.4f} mc={lmc}/{rmc} dp={dp_l:.2f}/{dp_r:.2f} "
                            f"v={int(self._counter_score_left_votes)}/{int(self._counter_score_right_votes)} kf={killfeed_lines_count} "
                            f"peak={best_seek:.2f}/{best_score:.2f} span={peak_span:.2f} emit={emit_seek:.2f} "
                            f"sf={int(cand['mask_hamming'])}/{int(cand['gray_hamming'])}/{cand['profile_delta']:.2f} "
                            f"w={cand.get('white_delta', 0.0):.3f}/{cand.get('near_white_delta', 0.0):.3f}/{int(cand.get('white_cc_delta', 0.0))} "
                            f"dv={int(cand.get('digit_verified', 0.0))}:{int(cand.get('digit_start', -1.0))}/{int(cand.get('digit_peak', -1.0))}->{int(cand.get('digit_cur', -1.0))}"
                            f"[{int(cand.get('digit_votes', 0.0))}/{int(cand.get('digit_votes_total', 0.0))}]"
                        ),
                        "game_clock_sec": -1,
                        "video_time_sec": int(max(0.0, emit_seek)),
                        "score_peak_seek_sec": float(emit_seek),
                        "side": side,
                    }
                )
                self._counter_score_last_side = side
                self._counter_score_last_side_seek = float(emit_seek)
                self._counter_score_last_seek_by_side[side] = float(emit_seek)
                self._counter_score_last_emit_any_seek = float(emit_seek)
                self._counter_score_recent_emits.append({"side": side, "seek": float(emit_seek), "score": float(best_score)})
            if self._counter_score_recent_emits:
                self._counter_score_recent_emits = [
                    x
                    for x in self._counter_score_recent_emits
                    if (seek_now - float(x.get("seek", -999.0))) <= 8.0
                ]
            for side in matured_sides:
                self._counter_score_peak_pending.pop(side, None)
            if matured_sides:
                self._counter_score_episode_hot = True
                self._counter_last_emit_seek_sec = seek_now
        else:
            # 2-phase confirm:
            # 1) global score change
            # 2) side confirm change (left/right)
            # 3) killfeed line exists
            if (
                (score_changed or allow_without_kf)
                and side_ready_any
                and (killfeed_present or allow_without_kf)
                and seek_jump > 0.05
                and not paused_like
            ):
                side = "left" if left_ready else "right"
                changes.append(
                    {
                        "event_type": "kill",
                        "confidence": 0.86,
                        "description": (
                            f"counter_region_change side={side} dl={dl} dr={dr} dcl={dcl} dcr={dcr} "
                            f"kf={killfeed_lines_count} lb={l_black:.2f}/{l_white:.3f} rb={r_black:.2f}/{r_white:.3f}"
                        ),
                        "game_clock_sec": -1,
                        "video_time_sec": int(max(0.0, seek_now)),
                        "side": side,
                    }
                )
                if side == "left":
                    self._counter_left_latched = True
                    self._counter_pending_left = 0
                else:
                    self._counter_right_latched = True
                    self._counter_pending_right = 0
                self._counter_last_emit_seek_sec = seek_now

        self._counter_prev_left_hash = lh
        self._counter_prev_right_hash = rh
        self._counter_prev_left_mask_hash = lmh
        self._counter_prev_right_mask_hash = rmh
        self._counter_prev_left_col_profile = list(lcp)
        self._counter_prev_left_row_profile = list(lrp)
        self._counter_prev_right_col_profile = list(rcp)
        self._counter_prev_right_row_profile = list(rrp)
        self._counter_prev_left_confirm_hash = lch
        self._counter_prev_right_confirm_hash = rch
        self._counter_prev_left_score_white_ratio = float(l_score_white)
        self._counter_prev_right_score_white_ratio = float(r_score_white)
        self._counter_prev_left_score_white_cc = int(l_score_white_cc)
        self._counter_prev_right_score_white_cc = int(r_score_white_cc)
        return (
            changes,
            (
                f"kills counter_regions dl={dl} dr={dr} dcl={dcl} dcr={dcr} "
                f"kf={killfeed_lines_count} confirm={int(confirm_any)} "
                f"left={int(confirm_left)}/{int(self._counter_left_latched)} "
                f"right={int(confirm_right)}/{int(self._counter_right_latched)} "
                f"pend={int(self._counter_pending_left)}/{int(self._counter_pending_right)} "
                f"lb={l_black:.2f}/{l_white:.3f} rb={r_black:.2f}/{r_white:.3f} "
                f"emitted={len(changes)}"
            ),
            {
                "ok": True,
                "left_ready": bool(left_ready),
                "right_ready": bool(right_ready),
                "confirm_left": bool(confirm_left),
                "confirm_right": bool(confirm_right),
                "score_changed": bool(score_changed),
                "killfeed_present": bool(killfeed_present),
                "allow_without_kf": bool(allow_without_kf),
                "dl": int(dl),
                "dr": int(dr),
                "dcl": int(dcl),
                "dcr": int(dcr),
                "dml": int(dml),
                "dmr": int(dmr),
                "dmmax": int(dmmax),
                "dmax": int(dmax),
                "lmr": float(lmr),
                "rmr": float(rmr),
                "lmc": int(lmc),
                "rmc": int(rmc),
                "dp_l": float(dp_l),
                "dp_r": float(dp_r),
                "dpmax": float(dpmax),
                "paused_like": bool(paused_like),
                "seek_now": float(seek_now),
                "seek_jump": float(seek_jump),
                "score_episode_hot": bool(self._counter_score_episode_hot),
                "score_left_votes": int(self._counter_score_left_votes),
                "score_right_votes": int(self._counter_score_right_votes),
                "score_left_valid": bool(lmc >= 3 and lmr >= 0.0040),
                "score_right_valid": bool(rmc >= 3 and rmr >= 0.0040),
                "score_left_raw": bool(
                    (lmc >= 3 and lmr >= 0.0040)
                    and ((dml >= 6 and dp_l >= 0.70) or (dl >= 7 and dml >= 2 and dp_l >= 0.70) or (dml >= 3 and dp_l >= 1.20))
                ),
                "score_right_raw": bool(
                    (rmc >= 3 and rmr >= 0.0040)
                    and ((dmr >= 6 and dp_r >= 0.70) or (dr >= 7 and dmr >= 2 and dp_r >= 0.70) or (dmr >= 3 and dp_r >= 1.20))
                ),
                "score_left_voted": bool(
                    ((lmc >= 3 and lmr >= 0.0040)
                     and ((dml >= 6 and dp_l >= 0.70) or (dl >= 7 and dml >= 2 and dp_l >= 0.70) or (dml >= 3 and dp_l >= 1.20)))
                    and (dml >= 6 or dp_l >= 0.75 or self._counter_score_left_votes >= 2)
                ),
                "score_right_voted": bool(
                    ((rmc >= 3 and rmr >= 0.0040)
                     and ((dmr >= 6 and dp_r >= 0.70) or (dr >= 7 and dmr >= 2 and dp_r >= 0.70) or (dmr >= 3 and dp_r >= 1.20)))
                    and (dmr >= 6 or dp_r >= 0.75 or self._counter_score_right_votes >= 2)
                ),
                "score_pending_count": int(len(self._counter_score_peak_pending)),
                "score_pending_left": bool("left" in self._counter_score_peak_pending),
                "score_pending_right": bool("right" in self._counter_score_peak_pending),
                "score_peak_left": float((self._counter_score_peak_pending.get("left") or {}).get("best_seek", -1.0)),
                "score_peak_right": float((self._counter_score_peak_pending.get("right") or {}).get("best_seek", -1.0)),
            },
        )

    @staticmethod
    def _bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
        ax1, ay1, aw, ah = a
        bx1, by1, bw, bh = b
        ax2, ay2 = ax1 + aw, ay1 + ah
        bx2, by2 = bx1 + bw, by1 + bh
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
        inter = iw * ih
        if inter <= 0.0:
            return 0.0
        union = max(1e-9, aw * ah + bw * bh - inter)
        return float(inter / union)

    def _build_kill_changes_from_tracks(
        self,
        lines: list[dict[str, Any]],
        tick: int,
        game_clock_sec: int,
        playback_seek_sec: float,
        counter_confirm_any: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        # Track hashes we've already converted to kill-events across ticks.
        for h, seen_tick in list(self._kill_seen_hashes.items()):
            if (tick - seen_tick) > self._kill_track_ttl_ticks:
                self._kill_seen_hashes.pop(h, None)

        prev_slot_hashes = dict(getattr(self, "_prev_slot_hashes", {}))
        changes: list[dict[str, Any]] = []
        current_slot_hashes: dict[int, str] = {}
        touched: set[int] = set()
        for line in lines:
            h = str(line.get("hash") or "")
            bb = line.get("bbox")
            slot_idx = _safe_int(line.get("slot_idx"))
            if not h or not isinstance(bb, (list, tuple)) or len(bb) != 4:
                continue
            if slot_idx is not None and int(slot_idx) >= 0 and int(slot_idx) not in current_slot_hashes:
                current_slot_hashes[int(slot_idx)] = h
            bbox = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
            best_id = None
            best_score = 0.0
            for tid, tr in self._kill_tracks.items():
                tr_bb = tr.get("bbox")
                if not isinstance(tr_bb, (list, tuple)) or len(tr_bb) != 4:
                    continue
                iou = self._bbox_iou(
                    bbox, (float(tr_bb[0]), float(tr_bb[1]), float(tr_bb[2]), float(tr_bb[3]))
                )
                same_hash = str(tr.get("hash") or "") == h
                dy = abs(float(tr_bb[1]) - float(bbox[1]))
                y_bonus = max(0.0, 0.25 - min(0.25, dy))
                tr_slot_idx = _safe_int(tr.get("slot_idx"))
                slot_penalty = 0.0
                if slot_idx is not None and tr_slot_idx is not None:
                    slot_delta = abs(int(slot_idx) - int(tr_slot_idx))
                    # Ignore unrealistic slot jumps.
                    if slot_delta > 2:
                        continue
                    if slot_delta > 1:
                        slot_penalty = min(0.40, 0.12 * float(slot_delta))
                    # For already emitted lines: allow only stable move upward by one slot
                    # (or same slot on jitter), otherwise do not rematch.
                    if bool(tr.get("emitted_once")) and not same_hash:
                        if not (int(slot_idx) == int(tr_slot_idx) or int(slot_idx) == int(tr_slot_idx) + 1):
                            continue
                        if iou < 0.30:
                            continue
                score = (0.7 if same_hash else 0.0) + 0.3 * iou + y_bonus - slot_penalty
                if score > best_score:
                    best_score = score
                    best_id = tid
            if best_id is not None and best_score >= 0.28:
                tr = self._kill_tracks[best_id]
                old_bb = tr.get("bbox") or bbox
                try:
                    ob = (float(old_bb[0]), float(old_bb[1]), float(old_bb[2]), float(old_bb[3]))
                except Exception:
                    ob = bbox
                # Temporal smoothing to avoid jittering boxes between adjacent ticks.
                # Update vertical position faster than horizontal to prevent
                # "yellow box above actual line" after feed shifts.
                alpha_xy = 0.55
                alpha_wh = 0.45
                tr["bbox"] = (
                    ob[0] * (1.0 - alpha_xy) + bbox[0] * alpha_xy,
                    ob[1] * (1.0 - alpha_xy) + bbox[1] * alpha_xy,
                    ob[2] * (1.0 - alpha_wh) + bbox[2] * alpha_wh,
                    ob[3] * (1.0 - alpha_wh) + bbox[3] * alpha_wh,
                )
                tr["hash"] = h
                if slot_idx is not None:
                    tr["slot_idx"] = int(slot_idx)
                tr["last_seen_tick"] = int(tick)
                tr["missed_ticks"] = 0
                tr["seen_count"] = int(tr.get("seen_count", 1)) + 1
                tr["confidence"] = max(float(tr.get("confidence", 0.0)), float(line.get("confidence", 0.0)))
                tr["sword_score"] = max(float(tr.get("sword_score", 0.0)), float(line.get("sword_score", 0.0)))
                tr["density_score"] = max(float(tr.get("density_score", 0.0)), float(line.get("density_score", 0.0)))
                tr["hero_pair_score"] = max(float(tr.get("hero_pair_score", 0.0)), float(line.get("hero_pair_score", 0.0)))
                tr["hero_blob_count"] = max(int(tr.get("hero_blob_count", 0)), int(line.get("hero_blob_count", 0)))
                tr["plus_count"] = max(int(tr.get("plus_count", 0)), int(line.get("plus_count", 0)))
                tr["combat_bg_score"] = max(float(tr.get("combat_bg_score", 0.0)), float(line.get("combat_bg_score", 0.0)))
                tr["text_score"] = max(float(tr.get("text_score", 0.0)), float(line.get("text_score", 0.0)))
                tr["text"] = str(line.get("text") or tr.get("text") or "")
                tr["text_hit"] = bool(line.get("text_hit")) or bool(tr.get("text_hit"))
                tr["text_negative"] = bool(line.get("text_negative")) or bool(tr.get("text_negative"))
                touched.add(best_id)
                continue
            tid = self._kill_track_next_id
            self._kill_track_next_id += 1
            self._kill_tracks[tid] = {
                "track_id": tid,
                "hash": h,
                "bbox": bbox,
                "slot_idx": int(slot_idx) if slot_idx is not None else -1,
                "first_slot_idx": int(slot_idx) if slot_idx is not None else -1,
                "first_seen_tick": int(tick),
                "last_seen_tick": int(tick),
                "missed_ticks": 0,
                "seen_count": 1,
                "confidence": float(line.get("confidence", 0.0)),
                "sword_score": float(line.get("sword_score", 0.0)),
                "density_score": float(line.get("density_score", 0.0)),
                "hero_pair_score": float(line.get("hero_pair_score", 0.0)),
                "hero_blob_count": int(line.get("hero_blob_count", 0)),
                "plus_count": int(line.get("plus_count", 0)),
                "combat_bg_score": float(line.get("combat_bg_score", 0.0)),
                "text_score": float(line.get("text_score", 0.0)),
                "text": str(line.get("text") or ""),
                "text_hit": bool(line.get("text_hit")),
                "text_negative": bool(line.get("text_negative")),
                "emitted_once": False,
                "state": "candidate",
            }
            touched.add(tid)

        for tid, tr in list(self._kill_tracks.items()):
            if tid not in touched:
                tr["missed_ticks"] = int(tr.get("missed_ticks", 0)) + 1
            # Remove counted lines immediately when they disappear from HUD.
            if bool(tr.get("emitted_once")) and int(tr.get("missed_ticks", 0)) > 0:
                self._kill_tracks.pop(tid, None)
                continue
            if int(tr.get("missed_ticks", 0)) > 2:
                self._kill_tracks.pop(tid, None)

        def _normalize_text(text: str) -> str:
            t = (text or "").lower().strip()
            t = t.replace("РЎвЂ", "Р Вµ")
            t = t.replace("|", " ")
            t = " ".join(t.split())
            return t

        def _is_non_kill_text(text: str) -> bool:
            t = _normalize_text(text)
            if not t:
                return False
            return any(
                tok in t
                for tok in (
                    "Р В±Р В°РЎв‚¬Р Р…РЎРЏ",
                    "tower",
                    "observer ward",
                    "sentry ward",
                    "observer",
                    "sentry",
                    "ward ",
                    "Р Р†РЎвЂ№Р С”РЎС“Р С—",
                    "Р Р†РЎвЂ№Р С”РЎС“Р С—Р В°Р ВµРЎвЂљРЎРѓРЎРЏ",
                    "aegis of the immortal",
                    "Р Р†Р С•Р В»РЎв‚¬Р ВµР В±РЎРѓРЎвЂљР Р†Р С•",
                    "Р Р†Р С•Р В»РЎв‚¬Р ВµР В±",
                    "scan",
                    "РЎРѓР С”Р В°Р Р…Р С‘РЎР‚РЎС“РЎР‹РЎвЂљ РЎвЂљР ВµРЎР‚РЎР‚Р С‘РЎвЂљР С•РЎР‚Р С‘РЎР‹",
                    "Р С—Р С•РЎРѓРЎвЂљРЎР‚Р С•Р в„–Р С”Р С‘ РЎРѓР С‘Р В»",
                    "Р С—Р С•РЎРѓРЎвЂљРЎР‚Р С•Р в„–Р С”Р С‘",
                    "РЎР‚Р ВµР С–Р ВµР Р…Р ВµРЎР‚Р В°РЎвЂ Р С‘РЎРЏ",
                    "РЎС“РЎРѓР С”Р С•РЎР‚Р ВµР Р…Р С‘Р Вµ",
                    "Р Т‘Р Р†Р С•Р в„–Р Р…Р С•Р в„– РЎС“РЎР‚Р С•Р Р…",
                    "Р Р…Р ВµР Р†Р С‘Р Т‘Р С‘Р СР С•РЎРѓРЎвЂљРЎРЉ",
                    "РЎР‚РЎС“Р Р…Р В° Р Р†Р С•Р Т‘РЎвЂ№",
                    "water rune",
                    "Р С”Р В°Р В·Р В°РЎР‚Р СРЎвЂ№ Р В±Р В»Р С‘Р В¶Р Р…Р ВµР С–Р С• Р В±Р С•РЎРЏ РЎРѓР С‘Р В»",
                    "Р С”Р В°Р В·Р В°РЎР‚Р СРЎвЂ№ Р Т‘Р В°Р В»РЎРЉР Р…Р ВµР С–Р С• Р В±Р С•РЎРЏ РЎРѓР С‘Р В»",
                    "Р В±Р С•Р С–Р В°РЎвЂљРЎРѓРЎвЂљР Р†Р С•",
                    "bounty rune",
                    "power rune",
                )
            )

        def _classify_slot_event(
            text: str,
            sword_score: float,
            plus_count: int = 0,
            hero_blob_count: int = 0,
            hero_pair_score: float = 0.0,
        ) -> str | None:
            t = _normalize_text(text)
            if _is_non_kill_text(t):
                return None
            # Visual fallback for OCR-poor frames: sword + hero blobs + reward pluses.
            # IMPORTANT: visual-only path is allowed only when counter confirm is present
            # (dark badge + white number in kills_left/right zones), otherwise it causes FPs.
            visual_kill_like = bool(
                float(sword_score) >= 0.24
                and int(hero_blob_count) >= 2
                and int(plus_count) >= 1
                and float(hero_pair_score) >= 0.90
                and bool(counter_confirm_any)
            )
            # If text is very short/noisy, allow only strong visual kill pattern.
            if len(t) < 4:
                return "kill" if visual_kill_like else None
            # Tower counter: "Р вЂР В°РЎв‚¬Р Р…РЎРЏ/Tower" + "Р С™Р В°Р В¶Р Т‘Р С•Р СРЎС“/everyone"
            if ("Р В±Р В°РЎв‚¬Р Р…РЎРЏ" in t or "tower" in t) and ("Р С”Р В°Р В¶Р Т‘Р С•Р СРЎС“" in t or "everyone" in t):
                return "tower_destroyed"
            # Courier counter.
            if (
                "Р С”РЎС“РЎР‚РЎРЉР ВµРЎР‚ РЎРѓР С‘Р В» РЎРѓР Р†Р ВµРЎвЂљР В°" in t
                or "Р С”РЎС“РЎР‚РЎРЉР ВµРЎР‚ РЎРѓР С‘Р В» РЎвЂљРЎРЉР СРЎвЂ№" in t
                or "radiant courier" in t
                or "dire courier" in t
                or "courier" in t
            ):
                return "courier_kill"
            # Kill rule: textual pattern first.
            # Accept slight OCR degradation by using stems.
            if (
                "Р СР ВµР В¶Р Т‘РЎС“" in t
                or "Р СР ВµР В¶" in t
                or "Р С•Р Т‘Р Р…Р С•Р СРЎС“" in t
                or "Р С•Р Т‘Р Р…" in t
                or "Р С–Р ВµРЎР‚Р С•РЎРЏР С" in t
                or "Р С–Р ВµРЎР‚Р С•РЎРЏР СР С‘" in t
                or "Р С–Р ВµРЎР‚Р С•РЎР‹" in t
                or "hero" in t
                or "heroes" in t
            ):
                return "kill"
            if visual_kill_like:
                return "kill"
            return None

        # Conservative rule to avoid false positives and duplicates:
        # count kill only when NEW bottom line is inserted AND previous bottom
        # line moves to slot1 in the same tick.
        prev0 = str(prev_slot_hashes.get(0) or "")
        cur0 = str(current_slot_hashes.get(0) or "")
        cur1 = str(current_slot_hashes.get(1) or "")
        is_bottom_insert = bool(prev0 and cur0 and cur1 and cur0 != prev0 and cur1 == prev0)
        # Soft fallback: in some frames slot1 is not segmented reliably even though
        # the bottom line clearly changed to a new event.
        is_bottom_replace_soft = bool(prev0 and cur0 and cur0 != prev0 and (not cur1 or cur1 != prev0))

        # Extra dedupe: while video is paused/seek not moving, don't emit repeatedly.
        seek_now = float(playback_seek_sec or 0.0)
        seek_jump = (
            abs(seek_now - float(self._last_tick_seek_sec))
            if self._last_tick_seek_sec >= 0.0
            else 999.0
        )
        seek_not_moving = self._last_kill_emit_seek_sec >= 0 and abs(seek_now - self._last_kill_emit_seek_sec) < 0.15

        if (is_bottom_insert or is_bottom_replace_soft) and cur0 and cur0 not in self._kill_seen_hashes and not seek_not_moving:
            tr_match: dict[str, Any] | None = None
            for tr in self._kill_tracks.values():
                if str(tr.get("hash") or "") == cur0:
                    tr_match = tr
                    break
            text = str((tr_match or {}).get("text") or "").lower()
            event_type = _classify_slot_event(
                text,
                float((tr_match or {}).get("sword_score", 0.0)),
                int((tr_match or {}).get("plus_count", 0)),
                int((tr_match or {}).get("hero_blob_count", 0)),
                float((tr_match or {}).get("hero_pair_score", 0.0)),
            )
            seen_count = int((tr_match or {}).get("seen_count", 1))
            text_score = float((tr_match or {}).get("text_score", 0.0))
            sword_score = float((tr_match or {}).get("sword_score", 0.0))
            plus_count = int((tr_match or {}).get("plus_count", 0))
            hero_blob_count = int((tr_match or {}).get("hero_blob_count", 0))
            hero_pair_score = float((tr_match or {}).get("hero_pair_score", 0.0))
            text_negative = bool((tr_match or {}).get("text_negative", False))
            # For soft replacement path require stronger textual confidence to avoid FPs.
            soft_ok = (
                "Р СР ВµР В¶Р Т‘РЎС“" in text
                or "Р СР ВµР В¶ " in text
                or "Р С•Р Т‘Р Р…Р С•Р СРЎС“" in text
                or "Р С•Р Т‘Р Р…" in text
                or "Р С–Р ВµРЎР‚Р С•РЎР‹" in text
                or "Р С–Р ВµРЎР‚Р С•РЎРЏР С" in text
                or "hero" in text
            )
            visual_ok = bool(
                sword_score >= 0.24 and plus_count >= 1 and hero_blob_count >= 2 and hero_pair_score >= 0.90
                and bool(counter_confirm_any)
            )
            # Hard block for known non-kill service/event text.
            if text_negative or _is_non_kill_text(text):
                visual_ok = False
                soft_ok = False
                event_type = None
            min_seen = 2 if is_bottom_insert else 3
            min_text_score = 0.25 if is_bottom_insert else 0.30
            reliable = bool((text_score >= min_text_score and (is_bottom_insert or soft_ok)) or visual_ok)
            # For visually strong kill rows, allow earlier emit to avoid missing short-lived lines.
            if visual_ok:
                min_seen = 1 if is_bottom_insert else 2
            if event_type is not None and seen_count >= min_seen and reliable:
                self._kill_seen_hashes[cur0] = int(tick)
                self._last_kill_emit_seek_sec = seek_now
                if tr_match is not None:
                    tr_match["emitted_once"] = True
                    tr_match["state"] = "emitted"
                changes.append(
                    {
                        "event_type": event_type,
                        "confidence": 0.9,
                        "description": f"killfeed_bottom_insert_{event_type}",
                        "game_clock_sec": int(game_clock_sec if game_clock_sec >= 0 else -1),
                        "video_time_sec": int(max(0.0, seek_now)),
                    }
                )

        # Fallback for "entered at mid-fight" or after seek jump:
        # If there was no bottom insertion this tick, allow one-time bootstrap emit
        # from currently visible lower slots (0..2), but only when seek advanced/jumped.
        if not changes and (seek_jump > 0.8 or not prev_slot_hashes):
            for slot in (0, 1, 2):
                h = str(current_slot_hashes.get(slot) or "")
                if not h or h in self._kill_seen_hashes:
                    continue
                tr_match: dict[str, Any] | None = None
                for tr in self._kill_tracks.values():
                    if str(tr.get("hash") or "") == h:
                        tr_match = tr
                        break
                text = str((tr_match or {}).get("text") or "").lower()
                event_type = _classify_slot_event(
                    text,
                    float((tr_match or {}).get("sword_score", 0.0)),
                    int((tr_match or {}).get("plus_count", 0)),
                    int((tr_match or {}).get("hero_blob_count", 0)),
                    float((tr_match or {}).get("hero_pair_score", 0.0)),
                )
                seen_count = int((tr_match or {}).get("seen_count", 1))
                text_score = float((tr_match or {}).get("text_score", 0.0))
                if event_type is None:
                    continue
                # bootstrap is allowed on seek jump, but still needs minimal text confidence.
                if seen_count < 1 or text_score < 0.22:
                    continue
                self._kill_seen_hashes[h] = int(tick)
                self._last_kill_emit_seek_sec = seek_now
                if tr_match is not None:
                    tr_match["emitted_once"] = True
                    tr_match["state"] = "emitted"
                changes.append(
                    {
                        "event_type": event_type,
                        "confidence": 0.88,
                        "description": f"killfeed_slot_bootstrap_{event_type}_s{slot}",
                        "game_clock_sec": int(game_clock_sec if game_clock_sec >= 0 else -1),
                        "video_time_sec": int(max(0.0, seek_now)),
                    }
                )
                break

        # Р С›Р В±Р Р…Р С•Р Р†Р В»РЎРЏР ВµР С РЎРѓР В»Р С•РЎвЂљРЎвЂ№ Р Т‘Р В»РЎРЏ РЎРѓР В»Р ВµР Т‘РЎС“РЎР‹РЎвЂ°Р ВµР С–Р С• РЎвЂљР С‘Р С”Р В°.
        self._prev_slot_hashes = dict(current_slot_hashes)
        self._last_tick_seek_sec = seek_now

        debug_tracks: list[dict[str, Any]] = []
        for tr in sorted(self._kill_tracks.values(), key=lambda x: float((x.get("bbox") or (0, 0, 0, 0))[1])):
            bb = tr.get("bbox") or (0.0, 0.0, 0.0, 0.0)
            debug_tracks.append(
                {
                    "track_id": int(tr.get("track_id", 0)),
                    "bbox": [float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])],
                    "state": str(tr.get("state") or "candidate"),
                    "emitted_once": bool(tr.get("emitted_once")),
                    "hash": str(tr.get("hash") or "")[:8],
                    "text": str(tr.get("text") or "")[:80],
                }
            )
        decision = f"kills tracks={len(debug_tracks)} cf={int(bool(counter_confirm_any))} emitted={len(changes)}"
        return changes, debug_tracks, decision

    def _build_confirmed_dota2_kill_changes(
        self,
        previous_state: dict[str, Any],
        current_state: dict[str, Any],
        tick: int,
        feed_hit: bool = False,
        feed_score: float = 0.0,
    ) -> tuple[list[dict[str, Any]], str]:
        prev_r = _safe_int(previous_state.get("score_radiant"))
        prev_d = _safe_int(previous_state.get("score_dire"))
        cur_r = _safe_int(current_state.get("score_radiant"))
        cur_d = _safe_int(current_state.get("score_dire"))
        gc = _safe_int(current_state.get("game_clock_sec"))
        if gc is None:
            gc = -1

        if prev_r is None or prev_r < 0 or prev_d is None or prev_d < 0:
            self._reset_kill_candidate()
            return [], "kills baseline_not_ready"
        if cur_r is None or cur_r < 0 or cur_d is None or cur_d < 0:
            # keep pending for one extra tick; then expire
            if self._kill_candidate_count > 0 and (tick - self._kill_candidate_tick) > 2:
                self._reset_kill_candidate()
                return [], "kills candidate_expired_unreadable"
            return [], "kills unreadable"

        dr = max(0, int(cur_r) - int(prev_r))
        dd = max(0, int(cur_d) - int(prev_d))
        delta = dr + dd

        # New candidate: score changed on this tick.
        if delta > 0 and self._kill_candidate_count <= 0:
            self._kill_candidate_count = min(3, int(delta))
            self._kill_candidate_target_r = int(cur_r)
            self._kill_candidate_target_d = int(cur_d)
            self._kill_candidate_game_sec = int(gc)
            self._kill_candidate_tick = int(tick)
            self._kill_candidate_feed_score = float(feed_score if feed_hit else 0.0)
            return [], (
                f"kills candidate_open delta={delta} target={cur_r}:{cur_d} "
                f"feed={int(feed_hit)}:{feed_score:.2f}"
            )

        # Candidate pending -> confirm when the same new score persists on next tick.
        if self._kill_candidate_count > 0:
            tr = self._kill_candidate_target_r
            td = self._kill_candidate_target_d
            score_persisted = tr is not None and td is not None and int(cur_r) == int(tr) and int(cur_d) == int(td)
            feed_confirmed = bool(feed_hit and feed_score >= 0.50)
            if score_persisted or feed_confirmed:
                cnt = min(3, int(self._kill_candidate_count))
                t_sec = int(gc if gc >= 0 else self._kill_candidate_game_sec)
                self._reset_kill_candidate()
                return (
                    [
                        {
                            "event_type": "kill",
                            "confidence": 0.93,
                            "description": "score_delta_confirmed_2ticks",
                            "game_clock_sec": int(t_sec),
                        }
                        for _ in range(cnt)
                    ],
                    (
                        f"kills confirmed count={cnt} score={cur_r}:{cur_d} "
                        f"by={'score_persisted' if score_persisted else 'feed_text'} "
                        f"feed={int(feed_hit)}:{feed_score:.2f}"
                    ),
                )
            if (tick - self._kill_candidate_tick) > 2:
                self._reset_kill_candidate()
                return [], "kills candidate_expired"
            return [], f"kills candidate_wait feed={int(feed_hit)}:{feed_score:.2f}"

        return [], "kills no_delta"

    async def _run(self, context: PipelineContext) -> None:
        graph = self._build_graph()
        app = graph.compile()
        state: dict[str, Any] = {"context": context}
        while not self._stop_event.is_set():
            state = await app.ainvoke(state)
            await asyncio.sleep(self._loop_interval_sec)

    def _build_graph(self) -> StateGraph:
        graph: StateGraph = StateGraph(dict)
        graph.add_node("capture_frame", self._node_capture_frame)
        graph.add_node("detect_changes", self._node_detect_changes)
        graph.add_node("persist_and_broadcast", self._node_persist_and_broadcast)

        graph.set_entry_point("capture_frame")
        graph.add_edge("capture_frame", "detect_changes")
        graph.add_conditional_edges(
            "detect_changes",
            self._route_after_detection,
            {"persist_and_broadcast": "persist_and_broadcast", "end": END},
        )
        graph.add_edge("persist_and_broadcast", END)
        return graph

    async def _node_capture_frame(self, state: dict[str, Any]) -> dict[str, Any]:
        ctx: PipelineContext = state["context"]
        ctx.tick += 1
        if not has_playback_sync():
            ctx.frame_bytes = None
            ctx.error = "waiting_playback_sync"
            await ws_manager.broadcast(
                {
                    "type": "pipeline_tick_debug",
                    "payload": {"line": f"tick_started {ctx.tick} waiting_playback_sync"},
                }
            )
            return {"context": ctx}
        if not get_playback_is_playing():
            ctx.frame_bytes = None
            ctx.frame_np = None
            ctx.error = "playback_paused"
            await ws_manager.broadcast(
                {
                    "type": "pipeline_tick_debug",
                    "payload": {"line": f"tick_started {ctx.tick} playback_paused"},
                }
            )
            return {"context": ctx}
        seek = float(get_playback_seek_seconds(ctx.tick))
        ctx.previous_playback_seek_sec = float(getattr(ctx, "playback_seek_sec", 0.0) or 0.0)
        ctx.playback_seek_sec = seek
        seek_hms = _format_seconds_hhmmss(seek)
        await ws_manager.broadcast(
            {
                "type": "pipeline_tick_debug",
                "payload": {"line": f"tick_started {ctx.tick} seek={seek_hms}"},
            }
        )
        ctx.frame_np = None
        # Local Dota2 path: OpenCV VideoCapture (no ffmpeg subprocess on every tick).
        if ctx.discipline == "dota2":
            local_path = resolve_local_media_file(ctx.page_video_url)
            if local_path:
                t0 = time.monotonic()
                frame_np = await asyncio.to_thread(
                    get_dota2_hud_reader().read_local_frame, local_path, seek
                )
                dt = time.monotonic() - t0
                if frame_np is not None:
                    ctx.frame_np = frame_np
                    ctx.frame_bytes = None
                    ctx.error = None
                    await ws_manager.broadcast(
                        {
                            "type": "pipeline_tick_debug",
                            "payload": {"line": f"tick_frame_ok {ctx.tick} local_cv in {dt:.2f}s"},
                        }
                    )
                    return {"context": ctx}

        # Fallback path: frame extraction via ffmpeg/yt-dlp.
        t0 = time.monotonic()
        frame = await asyncio.to_thread(extract_frame_from_page_video, ctx.page_video_url, seek, None)
        dt = time.monotonic() - t0
        ctx.frame_bytes = frame
        if frame:
            frame_hash = hashlib.blake2s(frame, digest_size=6).hexdigest()
            ctx.error = None
            await ws_manager.broadcast(
                {
                    "type": "pipeline_tick_debug",
                    "payload": {
                        "line": f"tick_frame_ok {ctx.tick} {len(frame)}B hash={frame_hash} in {dt:.2f}s"
                    },
                }
            )
        if not ctx.frame_bytes:
            ctx.error = ctx.error or "frame_not_extracted"
            global _last_frame_error_broadcast
            now = time.monotonic()
            if now - _last_frame_error_broadcast >= 25.0:
                _last_frame_error_broadcast = now
                detail = consume_last_frame_extract_hint()
                reason = f"frame_not_extracted (syncРІвЂ°в‚¬{int(seek)}s). ffmpeg + yt-dlp."
                if detail:
                    reason = f"{reason} {detail[:220]}"
                await ws_manager.broadcast(
                    {
                        "type": "pipeline_error",
                        "payload": {"reason": reason},
                    }
                )
        return {"context": ctx}

    def _dedup_kill_changes(self, filtered: list[dict[str, Any]]) -> list[dict[str, Any]]:
        deduped: list[dict[str, Any]] = []
        for item in filtered:
            gt = int(item.get("video_time_sec", item.get("game_time_sec", 0)))
            anchor = str(item.get("dedup_anchor") or item.get("palette_zone") or "")
            key = (str(item["event_type"]), gt, anchor)
            if key in self._recent_event_keys:
                continue
            self._recent_event_keys.add(key)
            deduped.append(item)
        if len(self._recent_event_keys) > 500:
            self._recent_event_keys = set(list(self._recent_event_keys)[-250:])
        return deduped

    def _dota2_detect_kill_step(
        self,
        frame_np: Any,
        tick: int,
        playback_seek_sec: float,
    ) -> dict[str, Any]:
        """
        Synchronous Dota2 kill detection for one frame (same logic as the live pipeline).
        Used by eval scripts and wrapped in asyncio.to_thread from _node_detect_changes.
        """
        current_state: dict[str, Any] = {
            "score_radiant": -1,
            "score_dire": -1,
            "game_clock_sec": -1,
        }
        prev_seek_before_step = float(self._last_tick_seek_sec)
        # Force score-only kill detection mode:
        # - disable kills_left/right badges
        # - disable killfeed lines/tracks
        enable_kill_badges = False
        enable_killfeed = False
        reader = get_dota2_hud_reader()
        counter_sig = reader.kill_counter_change_signal(frame_np)
        if not enable_kill_badges and isinstance(counter_sig, dict):
            counter_sig = dict(counter_sig)
            counter_sig["confirm_any"] = False
            counter_sig["confirm_left"] = False
            counter_sig["confirm_right"] = False
            pz0 = dict(counter_sig.get("per_zone_confirm") or {})
            for k in list(pz0.keys()):
                if "kills_left" in str(k) or "kills_right" in str(k):
                    pz0[k] = False
            counter_sig["per_zone_confirm"] = pz0

        feed_lines: list[Any] = []
        if enable_killfeed:
            feed_lines = reader.detect_kill_feed_lines(frame_np)
        counter_changes, counter_decision, counter_dbg = self._build_kill_changes_from_counter_regions(
            frame_np,
            tick,
            float(playback_seek_sec or 0.0),
            int(len(feed_lines)),
            kills_badges_enabled=enable_kill_badges,
        )
        if enable_killfeed:
            track_changes, debug_tracks, track_decision = self._build_kill_changes_from_tracks(
                feed_lines,
                tick,
                int(current_state.get("game_clock_sec", -1) or -1),
                float(playback_seek_sec or 0.0),
                bool((counter_sig or {}).get("confirm_any")),
            )
        else:
            track_changes, debug_tracks, track_decision = [], [], "killfeed_disabled"

        kpl = reader.dota2_palette_hud_signals(frame_np)
        pzc = dict((counter_sig or {}).get("per_zone_confirm") or {})
        # In score-only mode score_* flash is synced with emitted changes later in this function.
        pzc["score_left"] = False
        pzc["score_right"] = False
        if enable_kill_badges:
            for zk, zv in ((kpl or {}).get("kills_palette") or {}).items():
                pzc[str(zk)] = bool(zv)
        if counter_sig and isinstance(counter_sig, dict):
            counter_sig["per_zone_confirm"] = pzc

        seek_now_v = float(playback_seek_sec or 0.0)
        paused_v = (
            self._counter_last_emit_seek_sec >= 0
            and abs(seek_now_v - self._counter_last_emit_seek_sec) < 0.15
        )
        seek_jump_v = (
            abs(seek_now_v - prev_seek_before_step)
            if prev_seek_before_step >= 0
            else 999.0
        )

        sig_ok = bool((counter_sig or {}).get("ok"))
        dmax_hash = 0
        dmax_mask = 0
        mask_ratio_max = 0.0
        if counter_dbg and counter_dbg.get("ok"):
            dmax_hash = max(int(counter_dbg.get("dl", 0)), int(counter_dbg.get("dr", 0)))
            dmax_mask = max(int(counter_dbg.get("dml", 0)), int(counter_dbg.get("dmr", 0)))
            mask_ratio_max = max(float(counter_dbg.get("lmr", 0.0) or 0.0), float(counter_dbg.get("rmr", 0.0) or 0.0))
        digit_any = bool((kpl or {}).get("score_left_digit")) or bool(
            (kpl or {}).get("score_right_digit")
        )
        if not enable_killfeed and not enable_kill_badges:
            # Score-only mode: require agreement of gray + mask deltas and readable digit mask.
            f_score = bool(
                sig_ok
                and mask_ratio_max >= 0.0015
                and ((dmax_hash >= 7 and dmax_mask >= 2) or (dmax_mask >= 4 and dmax_hash >= 4))
            )
        else:
            f_score = bool(
                sig_ok
                and bool((counter_dbg or {}).get("score_changed"))
                and (digit_any or dmax_hash >= 11)
            )
        f_badge = bool(enable_kill_badges and (counter_sig or {}).get("confirm_any"))
        f_killfeed_change = bool(enable_killfeed and len(track_changes) > 0)
        f_killfeed_present = bool(
            enable_killfeed
            and int(len(feed_lines)) >= 2
            and (seek_jump_v > 0.60 or prev_seek_before_step < 0.0)
        )
        f_killfeed = bool(f_killfeed_change or f_killfeed_present)
        votes = int(f_score) + int(f_badge) + int(f_killfeed)

        palette_changes: list[dict[str, Any]] = []
        if enable_kill_badges and not paused_v and seek_jump_v > 0.05:
            palette_changes = self._kills_palette_edge_changes(
                dict((kpl or {}).get("kills_palette") or {}),
                seek_now_v,
            )

        voted_changes: list[dict[str, Any]] = []
        emit_reason = ""
        # With killfeed: gate = kf + (badge or strong score). Without killfeed: score signal only.
        score_strong = bool(f_score and dmax_hash >= 18)
        if enable_killfeed:
            emit_gate = bool(f_killfeed and (f_badge or score_strong))
        else:
            emit_gate = bool(f_score)
        anchor = self._dota2_kill_anchor_from_feed(feed_lines, seek_now_v)
        emit_candidate = bool(emit_gate and not paused_v and seek_jump_v > 0.05)
        edge = bool(emit_candidate and not self._dota2_emit_gate_prev)
        min_iv = float(self._dota2_kill_min_interval_seek)
        dt_last = seek_now_v - float(self._dota2_kill_last_emit_seek)
        same_episode = bool(
            bool(anchor)
            and bool(self._dota2_kill_last_emit_anchor)
            and anchor == self._dota2_kill_last_emit_anchor
            and self._dota2_kill_last_emit_seek > -100.0
            and dt_last < min_iv
        )
        should_emit = bool(emit_candidate and edge and not same_episode)

        if should_emit:
            # Prefer killfeed tracks over counter_regions (canonical event source).
            src_list = list(track_changes) if track_changes else list(counter_changes)
            voted_changes = []
            for src in src_list:
                if isinstance(src, dict):
                    row = dict(src)
                    row["dedup_anchor"] = anchor
                    voted_changes.append(row)
            if not voted_changes:
                voted_changes = [
                    {
                        "event_type": "kill",
                        "confidence": 0.80,
                        "description": "voted_kill (synthetic)",
                        "game_clock_sec": -1,
                        "video_time_sec": int(max(0.0, seek_now_v)),
                        "side": "unknown",
                        "dedup_anchor": anchor,
                    }
                ]
            parts = []
            if f_score:
                parts.append("sc")
            if f_badge:
                parts.append("bg")
            if f_killfeed:
                parts.append("kf")
            emit_reason = f"edge gate={'+'.join(parts)} a={anchor[:28]}"
            self._counter_last_emit_seek_sec = seek_now_v
            self._dota2_kill_last_emit_seek = seek_now_v
            self._dota2_kill_last_emit_anchor = anchor

        self._dota2_emit_gate_prev = emit_candidate

        # Score-only: counter_regions sets _counter_last_emit_seek_sec on emit, so paused_v is
        # true on the same tick and emit_candidate stays false — voted_changes never fills.
        # Green score flash comes from counter_dbg; use counter_changes as the emitted kill list.
        if not enable_killfeed and not enable_kill_badges:
            anchor_base = self._dota2_kill_anchor_from_feed(feed_lines, seek_now_v)
            changes = []
            for src in counter_changes:
                if isinstance(src, dict):
                    row = dict(src)
                    # Dedup key stable across ticks (was :t{tick} — every frame unique, no dedup).
                    row["dedup_anchor"] = f"{anchor_base}:sc:{row.get('side', 'u')}"
                    changes.append(row)
            if changes:
                emit_reason = f"score_direct n={len(changes)}"
                self._dota2_kill_last_emit_seek = seek_now_v
                self._dota2_kill_last_emit_anchor = anchor_base
        else:
            changes = list(voted_changes)
        filtered_changes: list[dict[str, Any]] = []
        for ch in changes:
            desc = str(ch.get("description") or "")
            if desc.startswith("killfeed_bottom_insert"):
                if (seek_now_v - float(self._last_bottom_insert_emit_seek_sec)) < 1.10:
                    continue
                self._last_bottom_insert_emit_seek_sec = seek_now_v
            filtered_changes.append(ch)
        changes = filtered_changes

        if not enable_killfeed and not enable_kill_badges and counter_sig and isinstance(counter_sig, dict):
            pzc_now = dict((counter_sig or {}).get("per_zone_confirm") or {})
            pzc_now["score_left"] = any(str(ch.get("side") or "") == "left" for ch in changes)
            pzc_now["score_right"] = any(str(ch.get("side") or "") == "right" for ch in changes)
            counter_sig["per_zone_confirm"] = pzc_now
        _kp = (kpl or {}).get("kills_palette") or {}
        _kpon = sum(1 for _k, _v in _kp.items() if _v)
        kill_decision = (
            f"kills pal={len(palette_changes)} slots_on={_kpon}/{max(1, len(_kp))} "
            f"sdL={float((kpl or {}).get('score_left_digit_ratio', 0.0)):.3f} "
            f"sdR={float((kpl or {}).get('score_right_digit_ratio', 0.0)):.3f} "
            f"kbd={int(enable_kill_badges)} kfe={int(enable_killfeed)} "
            f"kfc={int(f_killfeed_change)} kfp={int(f_killfeed_present)} "
            f"vote={votes} sc={int(f_score)} bg={int(f_badge)} kf={int(f_killfeed)} gate={int(emit_gate)} "
            f"edge={int(edge)} dup={int(same_episode)} emit={len(changes)} reason={emit_reason or 'none'} "
            f"| {counter_decision}"
        )
        return {
            "current_state": current_state,
            "changes": changes,
            "kill_decision": kill_decision,
            "feed_lines": feed_lines,
            "debug_tracks": debug_tracks,
            "counter_sig": counter_sig,
            "counter_dbg": counter_dbg,
            "counter_changes_count": int(len(counter_changes)),
            "status": "ok",
        }

    async def _node_detect_changes(self, state: dict[str, Any]) -> dict[str, Any]:
        ctx: PipelineContext = state["context"]
        if getattr(ctx, "error", None) == "playback_paused":
            ctx.changes = []
            return {"context": ctx}
        if not ctx.frame_bytes and ctx.frame_np is None:
            ctx.changes = []
            no_frame_line = f"HUD (tick {ctx.tick}): no video frame, HUD not updated"
            await ws_manager.broadcast(
                {
                    "type": "pipeline_hud_tick",
                    "payload": {
                        "discipline": ctx.discipline,
                        "tick": ctx.tick,
                        "line": no_frame_line,
                    },
                }
            )
            return {"context": ctx}
        prev_state_before = dict(ctx.previous_state)
        prev_state_before["_playback_seek_sec"] = float(
            prev_state_before.get("_playback_seek_sec", getattr(ctx, "previous_playback_seek_sec", 0.0)) or 0.0
        )
        prev_state_before["_current_playback_seek_sec"] = float(getattr(ctx, "playback_seek_sec", 0.0) or 0.0)
        t0 = time.monotonic()
        if ctx.discipline == "dota2" and ctx.frame_np is not None:
            # NOTE: score/time OCR disabled; kill path matches _dota2_detect_kill_step (sync worker).
            seek_v = float(getattr(ctx, "playback_seek_sec", 0.0) or 0.0)
            step = await asyncio.to_thread(self._dota2_detect_kill_step, ctx.frame_np, ctx.tick, seek_v)
            current_state = step["current_state"]
            changes = step["changes"]
            kill_decision = step["kill_decision"]
            feed_lines = step["feed_lines"]
            debug_tracks = step["debug_tracks"]
            counter_sig = step["counter_sig"]
            status = step["status"]
        else:
            current_state, changes, status = await asyncio.to_thread(
                detect_events_from_frame_with_ollama,
                frame_bytes=ctx.frame_bytes,
                discipline=ctx.discipline,
                previous_state=prev_state_before,
            )
        dt_detect = time.monotonic() - t0
        if ctx.discipline == "dota2":
            seek_now = float(getattr(ctx, "playback_seek_sec", 0.0) or 0.0)
            if "kill_decision" not in locals():
                kill_decision = "kills n/a"
            await ws_manager.broadcast(
                {
                    "type": "pipeline_tick_debug",
                    "payload": {
                        "line": (
                            f"tick_clock dota2 tick={ctx.tick} seek={seek_now:.1f}s "
                            f"detect={dt_detect:.2f}s {kill_decision}"
                        )
                    },
                }
            )
            if "debug_tracks" in locals():
                await ws_manager.broadcast(
                    {
                        "type": "pipeline_tick_debug",
                        "payload": {
                            "line": f"killfeed_debug tick={ctx.tick} lines={len(feed_lines)} tracks={len(debug_tracks)}"
                        },
                    }
                )
        filtered = normalize_and_filter_changes(
            discipline=ctx.discipline,
            previous_state=prev_state_before,
            current_state=current_state,
            changes=changes,
        )
        if isinstance(current_state, dict):
            current_state["_playback_seek_sec"] = float(getattr(ctx, "playback_seek_sec", 0.0) or 0.0)
        deduped = self._dedup_kill_changes(filtered)
        ctx.previous_state = current_state
        ctx.changes = deduped
        ctx.error = None if status == "ok" else status
        if status != "ok":
            global _last_ollama_error_broadcast
            now = time.monotonic()
            if now - _last_ollama_error_broadcast >= 45.0:
                _last_ollama_error_broadcast = now
                await ws_manager.broadcast({"type": "pipeline_error", "payload": {"reason": status}})
        line = build_pipeline_hud_line(
            ctx.discipline, ctx.previous_state, ctx.tick, playback_seek_sec=ctx.playback_seek_sec
        )
        await ws_manager.broadcast(
            {
                "type": "pipeline_hud_tick",
                "payload": {
                    "discipline": ctx.discipline,
                    "tick": ctx.tick,
                    "line": line,
                    "score_radiant": ctx.previous_state.get("score_radiant"),
                    "score_dire": ctx.previous_state.get("score_dire"),
                    "game_clock_sec": ctx.previous_state.get("game_clock_sec"),
                    "score_left": ctx.previous_state.get("score_left"),
                    "score_right": ctx.previous_state.get("score_right"),
                    "match_clock_sec": ctx.previous_state.get("match_clock_sec"),
                    "killfeed_tracks": debug_tracks if ctx.discipline == "dota2" and "debug_tracks" in locals() else [],
                    "counter_regions_debug": {},
                    "per_zone_confirm": (
                        dict((counter_sig or {}).get("per_zone_confirm") or {})
                        if ctx.discipline == "dota2" and "counter_sig" in locals()
                        else {}
                    ),
                },
            }
        )
        return {"context": ctx}

    async def _node_persist_and_broadcast(self, state: dict[str, Any]) -> dict[str, Any]:
        ctx: PipelineContext = state["context"]
        if not ctx.changes:
            return {"context": ctx}

        changes_snapshot = list(ctx.changes)

        def _persist_to_db(
            changes: list[dict[str, Any]],
        ) -> tuple[list[tuple[str, int, int, list[dict], str, str]], list[dict]]:
            db = SessionLocal()
            try:
                events: list[tuple[str, int, int, list[dict], str, str]] = []
                for change in changes:
                    event_type = str(change.get("event_type"))
                    vod_t = int(change.get("video_time_sec", change.get("game_time_sec", 0)))
                    hud_t = int(change.get("game_time_sec", change.get("video_time_sec", 0)))
                    description = str(change.get("description") or "")
                    side = str(change.get("side") or "")
                    payload = json.dumps(change, ensure_ascii=False)
                    affected = register_detected_event_and_score(
                        db, event_type=event_type, video_time_seconds=vod_t, raw_payload=payload
                    )
                    events.append((event_type, vod_t, hud_t, affected, description, side))
                # Leaderboard depends only on DB state after persistence.
                top10 = build_leaderboard(db)
                return events, top10
            finally:
                db.close()

        events, top10 = await asyncio.to_thread(_persist_to_db, changes_snapshot)

        for event_type, vod_t, hud_t, affected, description, side in events:
            # Apply scoring in the main thread to avoid races with in-memory deque.
            apply_scoring_to_feed(affected)
            first = affected[0] if affected else {}
            await ws_manager.broadcast(
                {
                    "type": "event_detected",
                    "payload": {
                        "event_type": event_type,
                        "video_time_sec": vod_t,
                        "game_time_sec": hud_t,
                        "source": "pipeline",
                        "description": description,
                        "side": side,
                        "event_confidence": first.get("event_confidence"),
                        "event_tier": first.get("event_tier"),
                        "event_window_sec": first.get("event_window_sec"),
                    },
                }
            )
            for row in affected:
                await ws_manager.broadcast({"type": "score_updated", "payload": row})

        if events:
            await ws_manager.broadcast({"type": "leaderboard_updated", "payload": {"top10": top10}})
        return {"context": ctx}

    def _route_after_detection(self, state: dict[str, Any]) -> str:
        ctx: PipelineContext = state["context"]
        if ctx.changes:
            return "persist_and_broadcast"
        return "end"


pipeline_manager = EventPipelineManager()


def reset_startup_pipeline_state() -> None:
    """Р РЋР С‘Р Р…РЎвЂ¦РЎР‚Р С•Р Р…Р Р…РЎвЂ№Р в„– РЎРѓР В±РЎР‚Р С•РЎРѓ Р С—Р В°Р в„–Р С—Р В»Р В°Р в„–Р Р…Р В° Р С—РЎР‚Р С‘ РЎРѓРЎвЂљР В°РЎР‚РЎвЂљР Вµ Р Р…Р С•Р Р†Р С•Р С–Р С• worker-Р С—РЎР‚Р С•РЎвЂ Р ВµРЎРѓРЎРѓР В° (Р В±Р ВµР В· await)."""
    global _last_frame_error_broadcast, _last_ollama_error_broadcast
    _last_frame_error_broadcast = 0.0
    _last_ollama_error_broadcast = 0.0
    pm = pipeline_manager
    pm._task = None
    pm._active_video_url = None
    pm._recent_event_keys.clear()
    pm._clock_base_game_sec = None
    pm._clock_base_seek_sec = None
    pm._clock_rate = 1.0
    pm._last_timer_ocr_sec = None
    pm._last_timer_ocr_seek = None
    pm._timer_stuck_count = 0
    pm._last_timer_final_sec = None
    pm._last_timer_final_seek = None
    pm._reset_kill_candidate()
    pm._reset_kill_tracks()
    pm._stop_event = asyncio.Event()


def _format_seconds_hhmmss(sec: float) -> str:
    if not isinstance(sec, (int, float)) or not (sec >= 0):
        return "00:00:00"
    s = int(round(float(sec)))
    hh = s // 3600
    mm = (s % 3600) // 60
    ss = s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"
























