from __future__ import annotations

import json
import os
import re
import threading
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DOTA2_MAX_CLOCK_SEC = 10 * 60 * 60

# BGR tuples (OpenCV). Source: user RGB specs for killfeed panel + score digits.
DOTA2_KILLFEED_BG_BGR: tuple[tuple[int, int, int], ...] = (
    (43, 48, 53),  # #35302b
    (35, 34, 28),  # #1c2223
    (42, 49, 51),  # #33312a
    (37, 38, 29),  # #1d2625
    (18, 17, 9),  # #091112
    (38, 36, 34),  # #222426
)
DOTA2_KILLFEED_TEXT_BGR: tuple[tuple[int, int, int], ...] = (
    (253, 254, 255),  # #fffefd
    (244, 244, 244),  # #f4f4f4
    (226, 232, 234),  # #eae8e2
    (252, 251, 248),  # #f8fbfc
    (248, 250, 246),  # #f6faf8
    (249, 249, 248),  # #f8f9f9
)
DOTA2_SCORE_DIGIT_BGR: tuple[tuple[int, int, int], ...] = (
    (255, 252, 250),  # #fafcff
    (252, 252, 252),  # #fcfcfc
    (253, 250, 248),  # #f8fafd
)


def _safe_int(value: object) -> int | None:
    try:
        return int(float(value))  # type: ignore[arg-type]
    except Exception:
        return None


def _safe_float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except Exception:
        return None


@dataclass
class HudState:
    score_radiant: int = -1
    score_dire: int = -1
    game_clock_sec: int = -1
    confidence: float = 0.0

    def to_dict(self) -> dict[str, int]:
        return {
            "score_radiant": int(self.score_radiant),
            "score_dire": int(self.score_dire),
            "game_clock_sec": int(self.game_clock_sec),
        }


class Dota2HudReader:
    """
    OpenCV-only Dota2 HUD reader:
    - timer from center HUD digits
    - kills from left/right counters
    - template training from local learning screenshots
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timer_templates: dict[int, list[Any]] = {i: [] for i in range(10)}
        self._score_templates: dict[int, list[Any]] = {i: [] for i in range(10)}
        self._learning_refs: list[tuple[Any, int, int, int]] = []
        self._templates_ready = False
        self._preloaded = False

        self._cap = None
        self._cap_path: str | None = None
        self._mapping = self._load_mapping()
        self._rapidocr = None
        self._timer_mlp = None
        self._score_mlp = None
        self._ocr_enabled = str(os.getenv("AI_GAME_DOTA2_OCR_ENABLED", "0")).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        self._mlp_enabled = str(os.getenv("AI_GAME_DOTA2_MLP_ENABLED", "0")).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )

    def _load_mapping(self) -> dict[str, Any]:
        p = Path(__file__).resolve().parent / "hud_mappings" / "dota2_hud.json"
        if not p.is_file():
            return {}
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _zone_norm(self, zone_name: str) -> tuple[float, float, float, float] | None:
        if not isinstance(self._mapping, dict):
            return None
        ref = self._mapping.get("reference_resolution") or {}
        zones = self._mapping.get("zones") or {}
        z = zones.get(zone_name) or {}
        try:
            rw = float(ref.get("width") or 1920.0)
            rh = float(ref.get("height") or 1080.0)
            x = float(z.get("x"))
            y = float(z.get("y"))
            w = float(z.get("w"))
            h = float(z.get("h"))
        except Exception:
            return None
        if rw <= 0 or rh <= 0 or w <= 0 or h <= 0:
            return None
        return (x / rw, y / rh, w / rw, h / rh)

    def _zone_crop(self, frame, zone_name: str):
        try:
            import cv2
        except Exception:
            return None
        if frame is None:
            return None
        zn = self._zone_norm(zone_name)
        if zn is None:
            return None
        x, y, w, h = zn
        h0, w0 = frame.shape[:2]
        x0 = max(0, min(int(w0 * x), w0 - 1))
        y0 = max(0, min(int(h0 * y), h0 - 1))
        ww = max(1, min(int(w0 * w), w0 - x0))
        hh = max(1, min(int(h0 * h), h0 - y0))
        roi = frame[y0 : y0 + hh, x0 : x0 + ww]
        if roi.size == 0:
            return None
        return roi

    @staticmethod
    def _bgr_palette_mask(image_bgr, palette: tuple[tuple[int, int, int], ...], tol: int) -> Any:
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        if image_bgr is None or not hasattr(image_bgr, "shape") or image_bgr.size == 0:
            return None
        acc = np.zeros(image_bgr.shape[:2], dtype=bool)
        for bb, gg, rr in palette:
            lo = (
                int(max(0, bb - tol)),
                int(max(0, gg - tol)),
                int(max(0, rr - tol)),
            )
            hi = (
                int(min(255, bb + tol)),
                int(min(255, gg + tol)),
                int(min(255, rr + tol)),
            )
            m = cv2.inRange(image_bgr, np.array(lo, dtype=np.uint8), np.array(hi, dtype=np.uint8)) > 0
            acc |= m
        return acc

    @staticmethod
    def _roi_killfeed_palette_active(
        roi_bgr,
        min_bg_ratio: float = 0.032,
        min_text_ratio: float = 0.0024,
        bg_tol: int = 24,
        text_tol: int = 22,
    ) -> tuple[bool, float, float]:
        import numpy as np

        if roi_bgr is None or roi_bgr.size == 0:
            return False, 0.0, 0.0
        bg_m = Dota2HudReader._bgr_palette_mask(roi_bgr, DOTA2_KILLFEED_BG_BGR, bg_tol)
        tx_m = Dota2HudReader._bgr_palette_mask(roi_bgr, DOTA2_KILLFEED_TEXT_BGR, text_tol)
        if bg_m is None or tx_m is None:
            return False, 0.0, 0.0
        area = float(roi_bgr.shape[0] * roi_bgr.shape[1])
        br = float(bg_m.sum()) / max(1.0, area)
        tr = float(tx_m.sum()) / max(1.0, area)
        return bool(br >= min_bg_ratio and tr >= min_text_ratio), br, tr

    @staticmethod
    def _roi_score_digit_palette_active(
        roi_bgr,
        min_ratio: float = 0.018,
        tol: int = 18,
    ) -> tuple[bool, float]:
        import numpy as np

        if roi_bgr is None or roi_bgr.size == 0:
            return False, 0.0
        m = Dota2HudReader._bgr_palette_mask(roi_bgr, DOTA2_SCORE_DIGIT_BGR, tol)
        if m is None:
            return False, 0.0
        area = float(roi_bgr.shape[0] * roi_bgr.shape[1])
        rr = float(m.sum()) / max(1.0, area)
        return bool(rr >= min_ratio), rr

    def dota2_palette_hud_signals(self, frame) -> dict[str, Any]:
        """
        Per-slot kill HUD palette on kills_left_1..5 / kills_right_1..5 (user colors).
        Score zones: bright digit palette for top kill score numbers.
        """
        out: dict[str, Any] = {
            "ok": False,
            "kills_palette": {},
            "kills_palette_bg": {},
            "kills_palette_text": {},
            "score_left_digit": False,
            "score_right_digit": False,
            "score_left_digit_ratio": 0.0,
            "score_right_digit_ratio": 0.0,
        }
        if frame is None:
            return out
        zones = (self._mapping.get("zones") or {}) if isinstance(self._mapping, dict) else {}
        left_keys = sorted(k for k in zones if str(k).startswith("kills_left_"))
        right_keys = sorted(k for k in zones if str(k).startswith("kills_right_"))
        if not left_keys and "kills_left_confirm" in zones:
            left_keys = ["kills_left_confirm"]
        if not right_keys and "kills_right_confirm" in zones:
            right_keys = ["kills_right_confirm"]
        for key in left_keys + right_keys:
            roi = self._zone_crop(frame, key)
            if roi is None or not roi.size:
                continue
            ok_z, br_z, tr_z = self._roi_killfeed_palette_active(roi)
            out["kills_palette"][key] = bool(ok_z)
            out["kills_palette_bg"][key] = float(br_z)
            out["kills_palette_text"][key] = float(tr_z)
            out["ok"] = True
        sl = self._zone_crop(frame, "score_left")
        sr = self._zone_crop(frame, "score_right")
        if sl is not None and sl.size:
            d_ok, dr = self._roi_score_digit_palette_active(sl)
            out["score_left_digit"] = bool(d_ok)
            out["score_left_digit_ratio"] = float(dr)
            out["ok"] = True
        if sr is not None and sr.size:
            d_ok, dr = self._roi_score_digit_palette_active(sr)
            out["score_right_digit"] = bool(d_ok)
            out["score_right_digit_ratio"] = float(dr)
            out["ok"] = True
        return out

    @staticmethod
    def _ahash64(gray_small) -> int:
        import numpy as np

        avg = float(gray_small.mean())
        bits = (gray_small >= avg).astype("uint8").reshape(-1)
        out = 0
        for b in bits.tolist():
            out = (out << 1) | int(b)
        return int(out)

    @staticmethod
    def _prep_score_zone_masked_gray(img_bgr, tol: int = 18, min_mask_ratio: float = 0.003) -> Any:
        """
        Grayscale 16x16 for score_left/right ahash: keep only palette-matched (white/near-white)
        digit pixels; zero the rest to ignore HUD chrome, glow, and background noise.
        Falls back to full ROI if the digit mask is too sparse (unstable / unreadable frame).
        """
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        if img_bgr is None or not hasattr(img_bgr, "shape") or img_bgr.size == 0:
            return None
        g = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        g = cv2.GaussianBlur(g, (3, 3), 0)
        mask = Dota2HudReader._bgr_palette_mask(img_bgr, DOTA2_SCORE_DIGIT_BGR, tol)
        if mask is None:
            return cv2.resize(g, (16, 16), interpolation=cv2.INTER_AREA)
        area = float(mask.size)
        mr = float(np.count_nonzero(mask)) / max(1.0, area)
        if mr < float(min_mask_ratio):
            return cv2.resize(g, (16, 16), interpolation=cv2.INTER_AREA)
        g_masked = np.zeros_like(g)
        g_masked[mask] = g[mask]
        return cv2.resize(g_masked, (16, 16), interpolation=cv2.INTER_AREA)

    def kill_counter_change_signal(self, frame) -> dict[str, float | int | bool]:
        """
        Lightweight signal from score counter zones (left/right).
        Does NOT read numeric values; only detects visual change.
        Score hashes use white-digit mask (see _prep_score_zone_masked_gray) to reduce noise.
        """
        try:
            import cv2
            import numpy as np
        except Exception:
            return {"ok": False, "left_hash": -1, "right_hash": -1}
        lz = self._zone_crop(frame, "score_left")
        rz = self._zone_crop(frame, "score_right")
        zones = (self._mapping.get("zones") or {}) if isinstance(self._mapping, dict) else {}
        left_keys = [k for k in zones.keys() if str(k).startswith("kills_left_")]
        right_keys = [k for k in zones.keys() if str(k).startswith("kills_right_")]
        # Backward compatibility with old single confirm zones.
        if not left_keys and "kills_left_confirm" in zones:
            left_keys = ["kills_left_confirm"]
        if not right_keys and "kills_right_confirm" in zones:
            right_keys = ["kills_right_confirm"]
        lz_list = [self._zone_crop(frame, k) for k in left_keys]
        rz_list = [self._zone_crop(frame, k) for k in right_keys]
        lz_list = [x for x in lz_list if x is not None]
        rz_list = [x for x in rz_list if x is not None]
        if lz is None or rz is None:
            return {"ok": False, "left_hash": -1, "right_hash": -1}
        if not lz_list:
            lz_list = [lz]
        if not rz_list:
            rz_list = [rz]

        def prep(img):
            g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            g = cv2.GaussianBlur(g, (3, 3), 0)
            # Normalize size and suppress tiny aliasing noise.
            g = cv2.resize(g, (16, 16), interpolation=cv2.INTER_AREA)
            return g

        def score_mask_features(img):
            """
            Stable score digit features:
            - masked gray ahash source (for continuity with existing logic)
            - binary 16x16 mask hash (more robust to glow/background noise)
            - mask ratio (quality signal for gating)
            """
            if img is None or not hasattr(img, "shape") or img.size == 0:
                return prep(img), -1, 0.0, 0, [0] * 16, [0] * 16, 0.0, 0.0, 0  # type: ignore[arg-type]
            g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            g = cv2.GaussianBlur(g, (3, 3), 0)
            mask = None
            mr = 0.0
            hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
            v = hsv[:, :, 2]
            s_ch = hsv[:, :, 1]
            # Two-stage white mask: strict anchors first, then adaptive near-white fallback.
            m_hsv_strict = cv2.inRange(hsv, (0, 0, 250), (180, 18, 255))
            m_hsv_fb = cv2.inRange(hsv, (0, 0, 242), (180, 28, 255))
            v_thr = max(242, int(np.percentile(v, 88)))
            m_hsv_dyn = ((v >= v_thr) & (s_ch <= 70)).astype("uint8") * 255
            last_pal = None
            for tol in (18, 22, 26, 30):
                m_pal = self._bgr_palette_mask(img, DOTA2_SCORE_DIGIT_BGR, tol)
                if m_pal is None:
                    continue
                last_pal = (m_pal.astype("uint8") * 255)
                m8 = (last_pal | m_hsv_strict).astype("uint8")
                m8 = cv2.morphologyEx(m8, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
                m8 = cv2.morphologyEx(m8, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
                rr = float((m8 > 0).mean()) if m8.size else 0.0
                mask = m8
                mr = rr
                if rr >= 0.0035:
                    break
            # Fallback for codec-blurred frames where strict white anchors collapse.
            if mask is None or mr < 0.0040:
                mfb = (m_hsv_fb | m_hsv_dyn).astype("uint8")
                if last_pal is not None:
                    mfb = (mfb | last_pal).astype("uint8")
                mfb = cv2.morphologyEx(mfb, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
                mfb = cv2.morphologyEx(mfb, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
                mask = mfb
                mr = float((mfb > 0).mean()) if mfb.size else 0.0
            if mask is None:
                return prep(img), -1, 0.0, 0, [0] * 16, [0] * 16, 0.0, 0.0, 0
            score_white_strict = cv2.inRange(hsv, (0, 0, 248), (180, 24, 255))
            score_white_near = cv2.inRange(hsv, (0, 0, 236), (180, 42, 255))
            swr = float((score_white_strict > 0).mean()) if score_white_strict.size else 0.0
            snwr = float((score_white_near > 0).mean()) if score_white_near.size else 0.0
            ncc, _, st_cc, _ = cv2.connectedComponentsWithStats(score_white_strict, 8)
            scc = 0
            area_all = max(1.0, float(score_white_strict.shape[0] * score_white_strict.shape[1]))
            for i in range(1, int(ncc)):
                area = int(st_cc[i][cv2.CC_STAT_AREA])
                if area < 2:
                    continue
                if float(area) / area_all > 0.40:
                    continue
                scc += 1
            g_masked = np.zeros_like(g)
            g_masked[mask > 0] = g[mask > 0]
            g16 = cv2.resize(g_masked, (16, 16), interpolation=cv2.INTER_AREA)
            b16 = cv2.resize(mask, (16, 16), interpolation=cv2.INTER_AREA)
            b16u = (b16 >= 96).astype("uint8")
            # 64-bit hash from binary mask occupancy.
            bits = b16u.reshape(-1)
            mh = 0
            for b in bits.tolist():
                mh = (mh << 1) | int(b)
            col_prof = b16u.sum(axis=0).astype("int16")
            row_prof = b16u.sum(axis=1).astype("int16")
            mcnt = int((mask > 0).sum())
            return g16, int(mh), float(mr), int(mcnt), col_prof.tolist(), row_prof.tolist(), float(swr), float(snwr), int(scc)

        lg, lmh, lmr, lmc, lcp, lrp, lswr, lsnwr, lscc = score_mask_features(lz)
        rg, rmh, rmr, rmc, rcp, rrp, rswr, rsnwr, rscc = score_mask_features(rz)
        lh = self._ahash64(lg)
        rh = self._ahash64(rg)

        def confirm_signal(img):
            """Detect kill counter strip: dark background with white digit(s), no portraits."""
            g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            g = cv2.GaussianBlur(g, (3, 3), 0)
            ih, iw = g.shape[:2]
            if ih < 4 or iw < 6:
                return False, 0.0, 0.0
            # Small ROI: no portraits — only dark matte background and light digit strokes.
            black = cv2.inRange(g, 0, 80)
            white = cv2.inRange(g, 185, 255)
            black_ratio = float((black > 0).mean()) if black.size else 0.0
            white_ratio = float((white > 0).mean()) if white.size else 0.0
            # White digits should be roughly centered.
            n, _, st, _ = cv2.connectedComponentsWithStats(white, 8)
            bright_cc = 0
            area_all = max(1.0, float(ih * iw))
            for i in range(1, n):
                bx, by, bw, bh, area = [int(v) for v in st[i]]
                if area < 4:
                    continue
                if float(area) / area_all > 0.30:
                    continue
                cx = bx + bw * 0.5
                cy = by + bh * 0.5
                if not (0.15 * iw <= cx <= 0.85 * iw and 0.10 * ih <= cy <= 0.90 * ih):
                    continue
                bright_cc += 1
            confirm = bool(black_ratio >= 0.32 and white_ratio >= 0.012 and bright_cc >= 1)
            return confirm, black_ratio, white_ratio

        l_stats = [confirm_signal(im) for im in lz_list]
        r_stats = [confirm_signal(im) for im in rz_list]

        # Per-zone confirm for kills_* (dark panel + white digit heuristic).
        per_zone_confirm: dict[str, bool] = {}
        for key, (ok, _br, _wr) in zip(left_keys, l_stats):
            per_zone_confirm[key] = bool(ok)
        for key, (ok, _br, _wr) in zip(right_keys, r_stats):
            per_zone_confirm[key] = bool(ok)
        per_zone_confirm["score_left"] = False
        per_zone_confirm["score_right"] = False

        l_ok = any(v[0] for v in l_stats)
        r_ok = any(v[0] for v in r_stats)
        l_black = max((v[1] for v in l_stats), default=0.0)
        l_white = max((v[2] for v in l_stats), default=0.0)
        r_black = max((v[1] for v in r_stats), default=0.0)
        r_white = max((v[2] for v in r_stats), default=0.0)

        def agg_hash(imgs):
            hs = []
            for im in imgs:
                gg = prep(im)
                hs.append(self._ahash64(gg))
            out = 0
            for h in hs:
                out ^= int(h)
            return int(out)
        l_confirm_hash = agg_hash(lz_list)
        r_confirm_hash = agg_hash(rz_list)
        return {
            "ok": True,
            "left_hash": int(lh),
            "right_hash": int(rh),
            "left_mask_hash": int(lmh),
            "right_mask_hash": int(rmh),
            "left_mask_ratio": float(lmr),
            "right_mask_ratio": float(rmr),
            "left_mask_count": int(lmc),
            "right_mask_count": int(rmc),
            "left_col_profile": lcp,
            "left_row_profile": lrp,
            "right_col_profile": rcp,
            "right_row_profile": rrp,
            "left_score_white_ratio": float(lswr),
            "right_score_white_ratio": float(rswr),
            "left_score_near_white_ratio": float(lsnwr),
            "right_score_near_white_ratio": float(rsnwr),
            "left_score_white_cc": int(lscc),
            "right_score_white_cc": int(rscc),
            "left_mean": float(lg.mean()),
            "right_mean": float(rg.mean()),
            "confirm_left": bool(l_ok),
            "confirm_right": bool(r_ok),
            "confirm_any": bool(l_ok or r_ok),
            "left_confirm_hash": int(l_confirm_hash),
            "right_confirm_hash": int(r_confirm_hash),
            "left_black_ratio": float(l_black),
            "left_white_ratio": float(l_white),
            "right_black_ratio": float(r_black),
            "right_white_ratio": float(r_white),
            "per_zone_confirm": per_zone_confirm,
        }

    def _zone_variants(self, zone_name: str, expand: float = 0.0) -> list[tuple[float, float, float, float]]:
        zn = self._zone_norm(zone_name)
        if zn is None:
            return []
        x, y, w, h = zn
        ex = max(0.0, float(expand))
        v = [
            (x, y, w, h),
            (max(0.0, x - ex), y, min(1.0 - max(0.0, x - ex), w + ex * 2.0), h),
            (
                max(0.0, x - ex * 0.5),
                y,
                min(1.0 - max(0.0, x - ex * 0.5), w + ex),
                min(1.0 - y, h + ex * 0.5),
            ),
        ]
        return v

    def reset_templates(self) -> None:
        with self._lock:
            self._timer_templates = {i: [] for i in range(10)}
            self._score_templates = {i: [] for i in range(10)}
            self._learning_refs = []
            self._templates_ready = False
            self._preloaded = False
            self._timer_mlp = None
            self._score_mlp = None

    def close_video(self) -> None:
        with self._lock:
            if self._cap is not None:
                try:
                    self._cap.release()
                except Exception:
                    pass
            self._cap = None
            self._cap_path = None

    def read_local_frame(self, abs_video_path: str, seek_seconds: float):
        try:
            import cv2
        except Exception:
            return None
        with self._lock:
            if self._cap is None or self._cap_path != abs_video_path:
                if self._cap is not None:
                    try:
                        self._cap.release()
                    except Exception:
                        pass
                self._cap = cv2.VideoCapture(abs_video_path)
                self._cap_path = abs_video_path if self._cap and self._cap.isOpened() else None
            cap = self._cap
            if cap is None or not cap.isOpened():
                return None
            ms = max(0.0, float(seek_seconds)) * 1000.0
            cap.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, frame = cap.read()
            if ok and frame is not None:
                return frame
            # one reopen retry
            try:
                cap.release()
            except Exception:
                pass
            self._cap = cv2.VideoCapture(abs_video_path)
            self._cap_path = abs_video_path if self._cap and self._cap.isOpened() else None
            cap = self._cap
            if cap is None or not cap.isOpened():
                return None
            cap.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, frame = cap.read()
            if ok and frame is not None:
                return frame
            return None

    def decode_frame(self, frame_bytes: bytes):
        if not frame_bytes:
            return None
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        return cv2.imdecode(np.frombuffer(frame_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)

    def preload_templates_from_learning(self, root: Path) -> dict[str, int | bool]:
        expected_times, expected_scores = self._parse_learning_readme(root / "README.md")
        shots_dirs = [root / "screenshots" / "dota2", root / "screenshots"]
        loaded = 0
        for idx, tsec in sorted(expected_times.items()):
            p = self._find_shot_file(idx, shots_dirs)
            if p is None:
                continue
            try:
                frame_bytes = p.read_bytes()
            except Exception:
                continue
            frame = self.decode_frame(frame_bytes)
            if frame is None:
                continue

            try:
                timer_patches = self._extract_timer_digits(frame)
                if timer_patches is not None:
                    self._bootstrap_timer_templates(timer_patches, int(tsec))
                    loaded += 1

                score = expected_scores.get(idx)
                if score is not None:
                    r, d = score
                    left_patches = self._extract_score_digits(frame, side="left")
                    right_patches = self._extract_score_digits(frame, side="right")
                    if left_patches:
                        self._bootstrap_score_templates(left_patches, int(r))
                    if right_patches:
                        self._bootstrap_score_templates(right_patches, int(d))
                    desc = self._hud_descriptor(frame)
                    if desc is not None:
                        self._learning_refs.append((desc, int(r), int(d), int(tsec)))
            except Exception:
                # Любые неожиданные ошибки OpenCV/NumPy на отдельных кадрах
                # не должны ломать запуск сервера — просто пропускаем такой кадр.
                continue

        synth_loaded_score, synth_loaded_time = self._preload_templates_from_synth(root)

        timer_cov = sum(1 for i in range(10) if self._timer_templates.get(i))
        score_cov = sum(1 for i in range(10) if self._score_templates.get(i))
        self._templates_ready = timer_cov >= 6 and score_cov >= 6
        self._preloaded = loaded > 0
        if self._mlp_enabled:
            self._timer_mlp = self._train_digit_mlp(self._timer_templates)
            self._score_mlp = self._train_digit_mlp(self._score_templates)
        else:
            self._timer_mlp = None
            self._score_mlp = None
        return {
            "enabled": True,
            "loaded_shots": loaded,
            "loaded_synth_score": synth_loaded_score,
            "loaded_synth_time": synth_loaded_time,
            "timer_digit_coverage": timer_cov,
            "score_digit_coverage": score_cov,
            "preloaded": self._preloaded,
            "ready": self._templates_ready,
            "ocr_enabled": bool(self._ocr_enabled),
            "mlp_enabled": bool(self._mlp_enabled),
            "timer_mlp_ready": bool(self._timer_mlp is not None),
            "score_mlp_ready": bool(self._score_mlp is not None),
        }

    def _preload_templates_from_synth(self, root: Path) -> tuple[int, int]:
        score_dir = root / "screenshots" / "dota2" / "score"
        time_dir = root / "screenshots" / "dota2" / "time"
        loaded_score = 0
        loaded_time = 0

        if score_dir.is_dir():
            for p in sorted(score_dir.glob("*.png")):
                m = re.match(r"(\d+)", p.stem)
                if not m:
                    continue
                value = int(m.group(1))
                try:
                    frame = self.decode_frame(p.read_bytes())
                except Exception:
                    continue
                if frame is None:
                    continue
                patches = self._extract_digits_from_chip(frame, expected_counts=(1, 2))
                if not patches:
                    continue
                self._bootstrap_score_templates(patches, value)
                loaded_score += 1

        if time_dir.is_dir():
            for p in sorted(time_dir.glob("*.png")):
                m = re.search(r"(\d{2})-(\d{2})", p.stem)
                if not m:
                    continue
                value = int(m.group(1)) * 60 + int(m.group(2))
                try:
                    frame = self.decode_frame(p.read_bytes())
                except Exception:
                    continue
                if frame is None:
                    continue
                patches = self._extract_digits_from_chip(frame, expected_counts=(3, 4))
                if not patches:
                    continue
                self._bootstrap_timer_templates(patches, value)
                loaded_time += 1

        return loaded_score, loaded_time

    def _extract_digits_from_chip(self, frame, expected_counts):
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        if frame is None:
            return None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        thr = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
        )
        variants = (thr, 255 - thr)
        gh, gw = gray.shape[:2]
        for b in variants:
            cnts, _ = cv2.findContours(b, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            boxes = []
            for c in cnts:
                x, y, bw, bh = cv2.boundingRect(c)
                if bh < int(0.30 * gh):
                    continue
                if bw < int(0.04 * gw) or bw > int(0.85 * gw):
                    continue
                area = bw * bh
                if area < int(0.003 * gw * gh):
                    continue
                boxes.append((x, y, bw, bh))
            if not boxes:
                continue
            boxes.sort(key=lambda k: k[0])
            if len(boxes) > max(expected_counts):
                boxes = sorted(boxes, key=lambda v: v[2] * v[3], reverse=True)[: max(expected_counts)]
                boxes.sort(key=lambda k: k[0])
            if len(boxes) not in expected_counts:
                continue
            out = []
            for x, y, bw, bh in boxes:
                patch = gray[max(0, y - 1) : min(gh, y + bh + 1), max(0, x - 1) : min(gw, x + bw + 1)]
                if patch.size == 0:
                    out = []
                    break
                patch = cv2.resize(patch, (28, 28), interpolation=cv2.INTER_LANCZOS4)
                arr = patch.astype("float32") / 255.0
                if arr.mean() > 0.55:
                    arr = 1.0 - arr
                out.append(arr)
            if out:
                return out
        return None

    def read_hud(self, frame, previous_state: dict[str, Any] | None = None) -> HudState:
        previous_state = previous_state or {}
        st = HudState()
        # 1) Fast path first: local CV/template classifiers.
        timer_patches = self._extract_timer_digits(frame)
        left_p = self._extract_score_digits(frame, side="left")
        right_p = self._extract_score_digits(frame, side="right")
        if timer_patches:
            t = self._classify_timer_mlp(timer_patches) if self._mlp_enabled else None
            if t is None:
                t = self._classify_timer(timer_patches)
            if t is not None:
                st.game_clock_sec = int(t)
        if left_p:
            left = self._classify_score_mlp(left_p) if self._mlp_enabled else None
            if left is None:
                left = self._classify_score(left_p)
            if left is not None:
                st.score_radiant = int(left)
        if right_p:
            right = self._classify_score_mlp(right_p) if self._mlp_enabled else None
            if right is None:
                right = self._classify_score(right_p)
            if right is not None:
                st.score_dire = int(right)

        # 2) Optional OCR fallback (disabled by default for latency/CPU).
        if self._ocr_enabled:
            if st.score_radiant < 0:
                ocr_l = self._read_score_with_ocr(frame, side="left")
                if ocr_l is not None:
                    st.score_radiant = int(ocr_l)
            if st.score_dire < 0:
                ocr_r = self._read_score_with_ocr(frame, side="right")
                if ocr_r is not None:
                    st.score_dire = int(ocr_r)
            if st.game_clock_sec < 0:
                ocr_t = self._read_timer_with_ocr(frame)
                if ocr_t is not None:
                    st.game_clock_sec = int(ocr_t)

        # 3) Anti-digit-drop guard for close seeks (e.g. 21 -> 1, 51:16 -> 5:58).
        prev_gc = _safe_int(previous_state.get("game_clock_sec"))
        prev_r = _safe_int(previous_state.get("score_radiant"))
        prev_d = _safe_int(previous_state.get("score_dire"))
        prev_seek = _safe_float(previous_state.get("_playback_seek_sec"))
        cur_seek = _safe_float(previous_state.get("_current_playback_seek_sec"))
        seek_jump = (
            abs(float(cur_seek) - float(prev_seek))
            if prev_seek is not None and cur_seek is not None
            else 0.0
        )
        if seek_jump <= 3.0:
            if prev_r is not None and prev_r >= 10 and 0 <= st.score_radiant < 10:
                st.score_radiant = int(prev_r)
            if prev_d is not None and prev_d >= 10 and 0 <= st.score_dire < 10:
                st.score_dire = int(prev_d)
            if prev_gc is not None and prev_gc >= 600 and 0 <= st.game_clock_sec < 600:
                st.game_clock_sec = int(prev_gc)

        # Memory-based fallback from local learning screenshots.
        # IMPORTANT: never overwrite already recognized values with reference labels,
        # otherwise we can "snap" to a wrong but similar frame (observed false 40:59/40:10).
        # Use references only to fill missing values.
        ref = self._match_learning_reference(frame)
        if ref is not None:
            rr, rd, rt = ref
            if rr >= 0 and st.score_radiant < 0:
                st.score_radiant = rr
            if rd >= 0 and st.score_dire < 0:
                st.score_dire = rd
            if rt >= 0 and st.game_clock_sec < 0:
                st.game_clock_sec = rt

        st = self._stabilize(st, previous_state)
        return st

    def _rapidocr_instance(self):
        if self._rapidocr is not None:
            return self._rapidocr
        try:
            from rapidocr_onnxruntime import RapidOCR

            self._rapidocr = RapidOCR()
        except Exception:
            self._rapidocr = False
        return self._rapidocr

    def _read_score_with_ocr(self, frame, side: str) -> int | None:
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        ocr = self._rapidocr_instance()
        if not ocr or frame is None:
            return None
        zone_name = "score_left" if side == "left" else "score_right"
        rois = self._zone_variants(zone_name, expand=0.004)
        if not rois:
            return None
        h0, w0 = frame.shape[:2]
        best: tuple[float, int] | None = None
        for rx, ry, rw, rh in rois:
            x0, y0 = int(w0 * rx), int(h0 * ry)
            ww, hh = int(w0 * rw), int(h0 * rh)
            x0 = max(0, min(x0, w0 - 1))
            y0 = max(0, min(y0, h0 - 1))
            ww = max(1, min(ww, w0 - x0))
            hh = max(1, min(hh, h0 - y0))
            roi = frame[y0 : y0 + hh, x0 : x0 + ww]
            if roi.size == 0:
                continue
            roi = cv2.resize(roi, (max(140, roi.shape[1] * 5), max(80, roi.shape[0] * 5)), interpolation=cv2.INTER_CUBIC)
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            gray = cv2.GaussianBlur(gray, (3, 3), 0)
            thr = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3)
            for img in (thr, 255 - thr):
                try:
                    res, _ = ocr(img)
                except Exception:
                    continue
                if not res:
                    continue
                for item in res:
                    if not isinstance(item, (list, tuple)) or len(item) < 3:
                        continue
                    txt = re.sub(r"\D", "", str(item[1]))
                    if not txt:
                        continue
                    if len(txt) > 2:
                        txt = txt[-2:]
                    try:
                        conf = float(item[2])
                    except Exception:
                        conf = 0.0
                    if conf < 0.35:
                        continue
                    v = int(txt)
                    if 0 <= v <= 80:
                        score = conf + (0.05 if len(txt) == 2 else 0.0)
                        if best is None or score > best[0]:
                            best = (score, v)
        return best[1] if best else None

    def _read_timer_with_ocr(self, frame) -> int | None:
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        ocr = self._rapidocr_instance()
        if not ocr or frame is None:
            return None
        rois = self._zone_variants("timer", expand=0.01)
        if not rois:
            return None
        h0, w0 = frame.shape[:2]
        best: tuple[float, int] | None = None
        for rx, ry, rw, rh in rois:
            x0, y0 = int(w0 * rx), int(h0 * ry)
            ww, hh = int(w0 * rw), int(h0 * rh)
            x0 = max(0, min(x0, w0 - 1))
            y0 = max(0, min(y0, h0 - 1))
            ww = max(1, min(ww, w0 - x0))
            hh = max(1, min(hh, h0 - y0))
            roi = frame[y0 : y0 + hh, x0 : x0 + ww]
            if roi.size == 0:
                continue
            roi = cv2.resize(roi, (max(220, roi.shape[1] * 5), max(100, roi.shape[0] * 5)), interpolation=cv2.INTER_CUBIC)
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            gray = cv2.GaussianBlur(gray, (3, 3), 0)
            thr = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3)
            for img in (thr, 255 - thr):
                try:
                    res, _ = ocr(img)
                except Exception:
                    continue
                if not res:
                    continue
                tokens: list[tuple[float, float, str]] = []
                for item in res:
                    if not isinstance(item, (list, tuple)) or len(item) < 3:
                        continue
                    box = item[0]
                    txt_raw = str(item[1]).strip().replace("O", "0")
                    txt = txt_raw.replace("пјљ", ":")
                    try:
                        conf = float(item[2])
                    except Exception:
                        conf = 0.0
                    if conf < 0.30:
                        continue
                    if not re.search(r"[0-9:]", txt):
                        continue
                    cx = 0.0
                    if isinstance(box, (list, tuple)) and box:
                        try:
                            cx = sum(float(p[0]) for p in box) / len(box)
                        except Exception:
                            cx = 0.0
                    tokens.append((cx, conf, txt))
                if not tokens:
                    continue
                tokens.sort(key=lambda t: t[0])
                joined = " ".join(t[2] for t in tokens)
                m = re.search(r"(\d{1,2})\s*[: ]\s*(\d{2})", joined)
                if not m:
                    d = re.sub(r"\D", "", joined)
                    if len(d) == 3:
                        m = re.match(r"(\d)(\d{2})", d)
                    elif len(d) >= 4:
                        m = re.match(r"(\d{2})(\d{2})", d[:4])
                if not m:
                    continue
                mm = int(m.group(1))
                ss = int(m.group(2))
                if not (0 <= mm <= 99 and 0 <= ss < 60):
                    continue
                val = mm * 60 + ss
                conf_avg = sum(t[1] for t in tokens) / max(1, len(tokens))
                if best is None or conf_avg > best[0]:
                    best = (conf_avg, val)
        return best[1] if best else None

    def detect_kill_feed_text_signal(self, frame) -> tuple[bool, float, str]:
        """
        Best-effort OCR signal from left kill-feed strip.
        Returns (hit, confidence_like, matched_text).
        """
        try:
            import cv2
            import numpy as np
        except Exception:
            return False, 0.0, ""
        if frame is None:
            return False, 0.0, ""
        ocr = self._rapidocr_instance()
        if not ocr:
            return False, 0.0, ""

        h, w = frame.shape[:2]
        # Left-center kill feed area where kill lines appear in broadcast overlays.
        z = self._zone_norm("kill_feed")
        if z is not None:
            zx, zy, zw, zh = z
            x0 = int(w * zx)
            y0 = int(h * zy)
            ww = int(w * zw)
            hh = int(h * zh)
        else:
            x0 = int(w * 0.02)
            y0 = int(h * 0.36)
            ww = int(w * 0.33)
            hh = int(h * 0.30)
        x0 = max(0, min(x0, w - 1))
        y0 = max(0, min(y0, h - 1))
        ww = max(1, min(ww, w - x0))
        hh = max(1, min(hh, h - y0))
        roi = frame[y0 : y0 + hh, x0 : x0 + ww]
        if roi.size == 0:
            return False, 0.0, ""

        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        thr = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
        )
        variants = [thr, 255 - thr]
        tokens = (
            "РјРµР¶РґСѓ",
            "РіРµСЂРѕСЏРјРё",
            "РѕРґРЅРѕРјСѓ",
            "РіРµСЂРѕСЋ",
        )
        best_text = ""
        best_score = 0.0
        for img in variants:
            try:
                res, _ = ocr(img)
            except Exception:
                continue
            if not res:
                continue
            for item in res:
                if not isinstance(item, (list, tuple)) or len(item) < 3:
                    continue
                txt = str(item[1]).strip().lower()
                if not txt:
                    continue
                try:
                    conf = float(item[2])
                except Exception:
                    conf = 0.0
                tscore = 0.0
                for tok in tokens:
                    if tok in txt:
                        tscore = max(tscore, conf)
                if tscore > best_score:
                    best_score = tscore
                    best_text = txt[:64]
        return best_score >= 0.42, float(best_score), best_text

    def detect_kill_feed_lines(self, frame) -> list[dict[str, Any]]:
        """
        Detect kill-feed rows inside mapped ROI.
        Returns rows sorted bottom->top with normalized bboxes and stable line hash.
        """
        try:
            import cv2
            import numpy as np
        except Exception:
            return []
        if frame is None:
            return []
        h, w = frame.shape[:2]
        z = self._zone_norm("kill_feed")
        if z is not None:
            zx, zy, zw, zh = z
            x0 = int(w * zx)
            y0 = int(h * zy)
            ww = int(w * zw)
            hh = int(h * zh)
        else:
            x0 = int(w * 0.02)
            y0 = int(h * 0.36)
            ww = int(w * 0.33)
            hh = int(h * 0.30)
        x0 = max(0, min(x0, w - 1))
        y0 = max(0, min(y0, h - 1))
        ww = max(1, min(ww, w - x0))
        hh = max(1, min(hh, h - y0))
        roi = frame[y0 : y0 + hh, x0 : x0 + ww]
        if roi.size == 0:
            return []

        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        rh, rw = gray.shape[:2]
        # Slot-based segmentation from bright HUD text/icons.
        # Calibrated bright threshold: reject most terrain while keeping HUD glyphs/icons.
        bin_bright = cv2.inRange(gray, 175, 255)
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        sat = hsv[:, :, 1]
        val = hsv[:, :, 2]
        # More selective color mask to avoid terrain/background noise.
        bin_color = cv2.inRange(sat, 90, 255) & cv2.inRange(val, 85, 255)
        bin1 = cv2.bitwise_or(bin_bright, bin_color)
        # Use bright-only profile for vertical row selection; color mask is noisy on terrain.
        row_profile = (bin_bright > 0).mean(axis=1).astype("float32")
        row_profile = cv2.GaussianBlur(row_profile.reshape(-1, 1), (1, 7), 0).reshape(-1)
        # Dota killfeed line geometry (user-calibrated):
        # - visual line height ~= 33 px @ 1080p
        # - Slots are fixed to the kill_feed ROI: slot 0 (newest) sits above the bottom by inset_bottom,
        #   then stack upward with a small gap (no density-based vertical drift).
        ref_h = 1080.0
        try:
            ref_h = float(((self._mapping.get("reference_resolution") or {}).get("height")) or 1080.0)
        except Exception:
            ref_h = 1080.0
        scale_y = max(0.2, min(2.5, float(h) / max(1.0, ref_h)))
        slot_h = max(8, int(round(28 * scale_y)))
        # 2 px @ 1080p: bottom inset inside kill_feed ROI (newest line not flush to ROI bottom).
        inset_bottom = max(0, int(round(4 * scale_y)))
        slot_gap = max(2, int(round(6 * scale_y)))
        segments: list[tuple[int, int]] = []
        y2 = rh - 1 - inset_bottom
        for _slot in range(6):
            if y2 < slot_h - 1:
                break
            y1 = y2 - slot_h + 1
            if y1 < 0:
                break
            segments.append((y1, y2))
            y2 = y1 - 1 - slot_gap
        if not segments:
            return []
        # Keep most active slots.
        scored_segments = []
        for seg_idx, (y1, y2) in enumerate(segments):
            rp = row_profile[y1 : y2 + 1]
            score = float(rp.mean()) if rp.size else 0.0
            scored_segments.append((score, y1, y2))
        # Sort by y (bottom first) to preserve slot order for later tracking.
        by_y_desc = sorted(scored_segments, key=lambda t: t[2], reverse=True)
        scored_segments.sort(key=lambda t: t[0], reverse=True)
        best_score = float(scored_segments[0][0]) if scored_segments else 0.0
        score_cut = max(0.028, best_score * 0.45)
        picked: list[tuple[int, int]] = []
        for _score, y1, y2 in scored_segments:
            if float(_score) < score_cut:
                continue
            picked.append((y1, y2))
            if len(picked) >= 6:
                break
        # Stability guard: always keep bottom 2 geometric slots if they exist.
        # This prevents collapse to lines=1 on adjacent ticks when score_cut is too strict.
        for _score, y1, y2 in by_y_desc[:2]:
            if (y1, y2) not in picked:
                picked.append((y1, y2))
        segments = sorted(picked, key=lambda s: s[0])

        ocr = self._rapidocr_instance()
        out: list[dict[str, Any]] = []
        token_words = ("РјРµР¶РґСѓ", "РѕРґРЅРѕРјСѓ", "РіРµСЂРѕСЋ", "РіРµСЂРѕСЏРјРё", "killing", "kill", "slain")
        negative_words = ("РІС‹РєСѓРї", "РІС‹РєСѓРїР°РµС‚СЃСЏ", "СЃРµСЂРёСЏ", "СЂР°Р·РјРµСЃС‚РёР»Рё", "РїРѕСЃС‚СЂРѕР№РєРё", "СѓРєСЂРµРїР»РµРЅС‹", "ward", "observer")
        for seg_idx, (y1, y2) in enumerate(segments):
            y1 = max(0, y1 - 2)
            y2 = min(rh - 1, y2 + 2)
            band_b = bin_bright[y1 : y2 + 1, :]
            band_c = bin_color[y1 : y2 + 1, :]
            # Emphasize both text and icons; close tiny holes.
            kx = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 3))
            band = cv2.morphologyEx(cv2.bitwise_or(band_b, band_c), cv2.MORPH_CLOSE, kx, iterations=1)
            if band.size == 0:
                continue
            band_density = float((band > 0).mean())
            # Keep horizontal bbox stable across frames.
            # Dynamic x-profile causes left/right jitter on moving terrain/background.
            x1, x2 = int(0.01 * rw), int(0.99 * rw)
            # But compute recognition cues in a tighter content window,
            # otherwise full-width background dilutes icon/text features.
            col_den = (band > 0).mean(axis=0).astype("float32")
            cthr = max(0.012, float(np.percentile(col_den, 65)) * 0.45)
            xs = np.where(col_den > cthr)[0]
            if len(xs) > 0:
                cx1 = max(0, int(xs.min()) - int(0.02 * rw))
                cx2 = min(rw - 1, int(xs.max()) + int(0.02 * rw))
            else:
                cx1 = int(0.10 * rw)
                cx2 = int(0.92 * rw)
            # Reject unstable tiny bands.
            if (x2 - x1 + 1) < int(0.20 * rw):
                continue
            if x2 <= x1 or y2 <= y1:
                continue
            line = roi[y1 : y2 + 1, x1 : x2 + 1]
            if line.size == 0:
                continue
            cue_line = roi[y1 : y2 + 1, cx1 : cx2 + 1]
            if cue_line.size == 0:
                cue_line = line
            # Sword-like bright icon proxy: compact bright blob near left-middle.
            lg = cv2.cvtColor(cue_line, cv2.COLOR_BGR2GRAY)
            lb = cv2.inRange(lg, 145, 255)
            n, _, st, _ = cv2.connectedComponentsWithStats(lb, 8)
            sword_score = 0.0
            sword_cx: float | None = None
            for i in range(1, n):
                bx, by, bw, bh, area = [int(v) for v in st[i]]
                if area < 6:
                    continue
                cx = bx + bw * 0.5
                cy = by + bh * 0.5
                line_area = max(1.0, float(line.shape[0] * line.shape[1]))
                cue_w = max(1.0, float(cue_line.shape[1]))
                cue_h = max(1.0, float(cue_line.shape[0]))
                area_rel = float(area) / max(1.0, (cue_w * cue_h))
                aspect = float(bw) / max(1.0, float(bh))
                # Sword icon is usually in central-left region and moderate size.
                if (
                    0.06 * cue_w <= cx <= 0.44 * cue_w
                    and 0.15 * cue_h <= cy <= 0.90 * cue_h
                    and 0.0018 <= area_rel <= 0.060
                    and 0.20 <= aspect <= 4.0
                ):
                    compact = min(bw, bh) / max(1.0, float(max(bw, bh)))
                    cur = min(1.0, 0.30 + compact + (area / 140.0))
                    if cur > sword_score:
                        sword_score = cur
                        sword_cx = float(cx)

            # Additional cue: hero portrait-like colored blobs around sword icon.
            # This helps reject non-kill announcements (tower/ward/buyback/etc).
            line_hsv = cv2.cvtColor(cue_line, cv2.COLOR_BGR2HSV)
            hs = line_hsv[:, :, 0]
            ss = line_hsv[:, :, 1]
            vs = line_hsv[:, :, 2]
            hero_mask = cv2.inRange(ss, 70, 255) & cv2.inRange(vs, 45, 250)
            hero_mask = cv2.morphologyEx(
                hero_mask,
                cv2.MORPH_OPEN,
                cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)),
                iterations=1,
            )
            hn, _, hst, _ = cv2.connectedComponentsWithStats(hero_mask, 8)
            hero_left = 0
            hero_right = 0
            hero_any = 0
            ref_cx = float(sword_cx) if sword_cx is not None else (0.40 * float(cue_line.shape[1]))
            line_area = max(1.0, float(cue_line.shape[0] * cue_line.shape[1]))
            for i in range(1, hn):
                bx, by, bw, bh, area = [int(v) for v in hst[i]]
                if area < 14:
                    continue
                area_rel = float(area) / line_area
                if area_rel < 0.0025 or area_rel > 0.18:
                    continue
                asp = float(bw) / max(1.0, float(bh))
                if asp < 0.35 or asp > 3.2:
                    continue
                cx = bx + bw * 0.5
                cy = by + bh * 0.5
                if not (0.08 * cue_line.shape[0] <= cy <= 0.95 * cue_line.shape[0]):
                    continue
                hero_any += 1
                if cx < (ref_cx - 0.06 * cue_line.shape[1]):
                    hero_left += 1
                if cx > (ref_cx + 0.06 * cue_line.shape[1]):
                    hero_right += 1
            hero_pair_score = 1.0 if (hero_left >= 1 and hero_right >= 1) else 0.0

            # Plus-sign cue in the reward section (e.g. "+ 573 + 768"),
            # common for real kill-feed lines and uncommon for non-kill notices.
            plus_mask = cv2.inRange(lg, 135, 255)
            pn, _, pst, _ = cv2.connectedComponentsWithStats(plus_mask, 8)
            plus_count = 0
            for i in range(1, pn):
                bx, by, bw, bh, area = [int(v) for v in pst[i]]
                if area < 4 or area > 260:
                    continue
                if bw < 2 or bh < 2:
                    continue
                asp = float(bw) / max(1.0, float(bh))
                if asp < 0.30 or asp > 2.5:
                    continue
                fill = float(area) / max(1.0, float(bw * bh))
                if fill < 0.08 or fill > 0.85:
                    continue
                cx = bx + bw * 0.5
                cy = by + bh * 0.5
                if not (0.32 * cue_line.shape[1] <= cx <= 0.86 * cue_line.shape[1]):
                    continue
                if not (0.10 * cue_line.shape[0] <= cy <= 0.90 * cue_line.shape[0]):
                    continue
                plus_count += 1

            # Combat-colored (red) background cue in line area.
            # Helps detect killfeed rows when sword OCR cues are weak.
            red_mask = (
                (cv2.inRange(hs, 0, 14) | cv2.inRange(hs, 165, 179))
                & cv2.inRange(ss, 70, 255)
                & cv2.inRange(vs, 35, 245)
            )
            combat_bg_score = float((red_mask > 0).mean()) if red_mask.size else 0.0

            text = ""
            text_score = 0.0
            text_hit = False
            text_negative = False
            if ocr:
                ocr_variants = []
                try:
                    # Base grayscale line.
                    ocr_variants.append(lg)
                    # Adaptive thresholds usually help on mixed background.
                    thr = cv2.adaptiveThreshold(
                        lg, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
                    )
                    ocr_variants.append(thr)
                    ocr_variants.append(255 - thr)
                    # Upscale for small glyphs in killfeed.
                    lg_up = cv2.resize(lg, None, fx=1.8, fy=1.8, interpolation=cv2.INTER_CUBIC)
                    ocr_variants.append(lg_up)
                    thr_up = cv2.adaptiveThreshold(
                        lg_up, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
                    )
                    ocr_variants.append(thr_up)
                    ocr_variants.append(255 - thr_up)
                except Exception:
                    ocr_variants = [lg]
                best_text = ""
                best_score = 0.0
                for img in ocr_variants:
                    try:
                        res, _ = ocr(img)
                    except Exception:
                        res = None
                    if not res:
                        continue
                    parts = []
                    confs = []
                    for item in res:
                        if not isinstance(item, (list, tuple)) or len(item) < 3:
                            continue
                        t = str(item[1]).strip().lower()
                        if not t:
                            continue
                        parts.append(t)
                        try:
                            confs.append(float(item[2]))
                        except Exception:
                            pass
                    if not parts:
                        continue
                    cand_text = " ".join(parts)[:180]
                    cand_score = float(sum(confs) / max(1, len(confs))) if confs else 0.0
                    # Prefer text containing explicit killfeed words.
                    if any(tok in cand_text for tok in token_words):
                        cand_score += 0.15
                    if any(tok in cand_text for tok in negative_words):
                        cand_score += 0.05
                    if cand_score > best_score:
                        best_score = cand_score
                        best_text = cand_text
                if best_text:
                    text = best_text
                    text_score = float(min(1.0, best_score))
                    text_hit = any(tok in text for tok in token_words)
                    text_negative = any(tok in text for tok in negative_words)

            # Stable hash from binarized mask (less sensitive to moving map/background).
            line_mask = cv2.adaptiveThreshold(
                lg, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 21, 3
            )
            hs = cv2.resize(line_mask, (40, 10), interpolation=cv2.INTER_AREA)
            hkey = hashlib.blake2s(hs.tobytes(), digest_size=8).hexdigest()
            density_score = min(1.0, band_density / 0.12) if band_density > 0 else 0.0
            conf = min(
                1.0,
                max(
                    0.55 * sword_score + 0.45 * text_score + (0.15 if text_hit else 0.0),
                    0.30 * density_score + 0.40 * sword_score + 0.30 * text_score + (0.10 if text_hit else 0.0),
                ),
            )
            # Reject only very weak slots (keep line recall high; filtering is finalized in tracking stage).
            if conf < 0.20 and sword_score < 0.10 and plus_count <= 0 and hero_any <= 0 and not text_hit:
                continue
            # Convert line bbox to full-frame normalized coords.
            fx1 = x0 + x1
            fy1 = y0 + y1
            fw = x2 - x1 + 1
            fh = y2 - y1 + 1
            out.append(
                {
                    "hash": hkey,
                    "bbox": (
                        float(fx1) / max(1.0, float(w)),
                        float(fy1) / max(1.0, float(h)),
                        float(fw) / max(1.0, float(w)),
                        float(fh) / max(1.0, float(h)),
                    ),
                    "confidence": float(conf),
                    "sword_score": float(sword_score),
                    "density_score": float(density_score),
                    "text_score": float(text_score),
                    "text_hit": bool(text_hit),
                    "text_negative": bool(text_negative),
                    "hero_pair_score": float(hero_pair_score),
                    "hero_blob_count": int(hero_any),
                    "plus_count": int(plus_count),
                    "combat_bg_score": float(combat_bg_score),
                    # Slot index from bottom (0 = newest bottom line).
                    "slot_idx": int(max(0, len(segments) - 1 - seg_idx)),
                    "text": text,
                }
            )
        # New lines in Dota appear at bottom.
        out.sort(key=lambda row: row["bbox"][1], reverse=True)
        return out[:8]

    def _find_shot_file(self, idx: int, roots: list[Path]) -> Path | None:
        for r in roots:
            p = r / f"{idx}.png"
            if p.is_file():
                return p
        return None

    def _parse_learning_readme(self, readme_path: Path) -> tuple[dict[int, int], dict[int, tuple[int, int]]]:
        times: dict[int, int] = {}
        scores: dict[int, tuple[int, int]] = {}
        if not readme_path.is_file():
            return times, scores
        try:
            text = readme_path.read_text(encoding="utf-8")
        except Exception:
            return times, scores
        pat = re.compile(r"- screenshot (\d+)\{(?P<body>.*?)\n\}", re.S)
        for m in pat.finditer(text):
            idx = int(m.group(1))
            body = m.group("body")
            tm = re.search(r"expected time:\s*([0-9]{1,2}):([0-9]{2})", body)
            if tm:
                times[idx] = int(tm.group(1)) * 60 + int(tm.group(2))
            sm = re.search(r"expected deathsCount:\s*(\d{1,3})\s*:\s*(\d{1,3})", body)
            if sm:
                scores[idx] = (int(sm.group(1)), int(sm.group(2)))
        return times, scores

    def _extract_timer_digits(self, frame):
        roi_variants = self._zone_variants("timer", expand=0.010)
        if not roi_variants:
            roi_variants = [(0.455, 0.00, 0.09, 0.11), (0.445, 0.00, 0.11, 0.12), (0.435, 0.00, 0.13, 0.13)]
        return self._extract_digits_generic(frame, roi_variants=roi_variants, expected_counts=(3, 4))

    def _extract_score_digits(self, frame, side: str):
        if side == "left":
            roi_variants = self._zone_variants("score_left", expand=0.006)
            if not roi_variants:
                roi_variants = [(0.458, 0.002, 0.030, 0.052), (0.452, 0.000, 0.036, 0.060)]
        else:
            roi_variants = self._zone_variants("score_right", expand=0.006)
            if not roi_variants:
                roi_variants = [(0.512, 0.002, 0.030, 0.052), (0.512, 0.000, 0.036, 0.060)]
        return self._extract_digits_generic(frame, roi_variants=roi_variants, expected_counts=(1, 2))

    def _extract_digits_generic(self, frame, roi_variants, expected_counts):
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        if frame is None:
            return None
        h0, w0 = frame.shape[:2]
        for rx, ry, rw, rh in roi_variants:
            x0, y0 = int(w0 * rx), int(h0 * ry)
            ww, hh = int(w0 * rw), int(h0 * rh)
            x0 = max(0, min(x0, w0 - 1))
            y0 = max(0, min(y0, h0 - 1))
            ww = max(1, min(ww, w0 - x0))
            hh = max(1, min(hh, h0 - y0))
            roi = frame[y0 : y0 + hh, x0 : x0 + ww]

            # Large upscales are expensive and were causing high per-tick latency.
            # 560 keeps enough detail for HUD digits while reducing CPU load a lot.
            tw = 560
            scale = tw / max(1, roi.shape[1])
            roi = cv2.resize(roi, (tw, int(roi.shape[0] * scale)), interpolation=cv2.INTER_LANCZOS4)
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            gray = cv2.GaussianBlur(gray, (3, 3), 0)
            thr = cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 3
            )
            variants = (thr, 255 - thr)
            gh, gw = gray.shape[:2]
            for b in variants:
                cnts, _ = cv2.findContours(b, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                boxes = []
                for c in cnts:
                    x, y, bw, bh = cv2.boundingRect(c)
                    if bh < int(0.22 * gh):
                        continue
                    if bw < int(0.010 * gw) or bw > int(0.45 * gw):
                        continue
                    area = bw * bh
                    if area < int(0.0005 * gw * gh):
                        continue
                    boxes.append((x, y, bw, bh))
                if not boxes:
                    continue
                boxes.sort(key=lambda k: k[0])
                if len(boxes) > 6:
                    boxes = sorted(boxes, key=lambda v: v[2] * v[3], reverse=True)[:6]
                    boxes.sort(key=lambda k: k[0])
                if len(boxes) not in expected_counts:
                    if any(len(boxes) > c for c in expected_counts):
                        target = max(expected_counts)
                        boxes = boxes[-target:]
                    else:
                        continue
                out = []
                for x, y, bw, bh in boxes:
                    patch = gray[max(0, y - 2) : min(gh, y + bh + 2), max(0, x - 2) : min(gw, x + bw + 2)]
                    if patch.size == 0:
                        out = []
                        break
                    patch = cv2.resize(patch, (28, 28), interpolation=cv2.INTER_LANCZOS4)
                    arr = patch.astype("float32") / 255.0
                    if arr.mean() > 0.55:
                        arr = 1.0 - arr
                    out.append(arr)
                if out:
                    return out
        return None

    def _bootstrap_timer_templates(self, patches, timer_sec: int) -> None:
        if not patches or timer_sec < 0 or timer_sec > DOTA2_MAX_CLOCK_SEC:
            return
        mm = timer_sec // 60
        ss = timer_sec % 60
        if len(patches) == 4:
            labels = [mm // 10, mm % 10, ss // 10, ss % 10]
        elif len(patches) == 3:
            labels = [mm % 10, ss // 10, ss % 10]
        else:
            return
        for lbl, patch in zip(labels, patches):
            if 0 <= lbl <= 9 and len(self._timer_templates[lbl]) < 16:
                self._timer_templates[lbl].append(patch)

    def _bootstrap_score_templates(self, patches, score_value: int) -> None:
        digits = [int(ch) for ch in str(max(0, min(999, int(score_value))))]
        if len(digits) != len(patches):
            if len(digits) < len(patches):
                digits = [0] * (len(patches) - len(digits)) + digits
            else:
                digits = digits[-len(patches) :]
        for lbl, patch in zip(digits, patches):
            if 0 <= lbl <= 9 and len(self._score_templates[lbl]) < 20:
                self._score_templates[lbl].append(patch)

    def _classify_timer(self, patches) -> int | None:
        digits = self._classify_digits(patches, self._timer_templates, threshold=0.34)
        if not digits:
            return None
        if len(digits) == 4:
            mm = digits[0] * 10 + digits[1]
            ss = digits[2] * 10 + digits[3]
        elif len(digits) == 3:
            mm = digits[0]
            ss = digits[1] * 10 + digits[2]
        else:
            return None
        if not (0 <= ss < 60):
            return None
        t = mm * 60 + ss
        return t if 0 <= t <= DOTA2_MAX_CLOCK_SEC else None

    def _classify_timer_mlp(self, patches) -> int | None:
        digits = self._classify_digits_mlp(patches, self._timer_mlp, min_prob=0.58)
        if not digits:
            return None
        if len(digits) == 4:
            mm = digits[0] * 10 + digits[1]
            ss = digits[2] * 10 + digits[3]
        elif len(digits) == 3:
            mm = digits[0]
            ss = digits[1] * 10 + digits[2]
        else:
            return None
        if not (0 <= ss < 60):
            return None
        t = mm * 60 + ss
        return t if 0 <= t <= DOTA2_MAX_CLOCK_SEC else None

    def _classify_score(self, patches) -> int | None:
        digits = self._classify_digits(patches, self._score_templates, threshold=0.28)
        if not digits:
            return None
        out = int("".join(str(d) for d in digits))
        if out > 60:
            return None
        return out

    def _classify_score_mlp(self, patches) -> int | None:
        digits = self._classify_digits_mlp(patches, self._score_mlp, min_prob=0.55)
        if not digits:
            return None
        out = int("".join(str(d) for d in digits))
        if out > 80:
            return None
        return out

    def _classify_digits(self, patches, templates: dict[int, list[Any]], threshold: float) -> list[int] | None:
        if not patches:
            return None
        out: list[int] = []
        for p in patches:
            best_d = None
            best_s = -1.0
            for d in range(10):
                lst = templates.get(d, [])
                for t in lst:
                    sim = self._cosine(p, t)
                    if sim > best_s:
                        best_s = sim
                        best_d = d
            if best_d is None or best_s < threshold:
                return None
            out.append(int(best_d))
        return out

    def _classify_digits_mlp(self, patches, mlp, min_prob: float) -> list[int] | None:
        if not patches or mlp is None:
            return None
        try:
            import numpy as np
        except Exception:
            return None
        out: list[int] = []
        for p in patches:
            x = p.reshape(1, -1).astype("float32")
            _retval, pred = mlp.predict(x)
            if pred is None or len(pred) == 0:
                return None
            probs = pred[0]
            d = int(np.argmax(probs))
            conf = float(probs[d])
            if conf < float(min_prob):
                return None
            out.append(d)
        return out

    def _train_digit_mlp(self, templates: dict[int, list[Any]]):
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        xs = []
        ys = []
        for d in range(10):
            for p in templates.get(d, []):
                arr = p.astype("float32")
                xs.append(arr.reshape(-1))
                ys.append(int(d))
                # Tiny augmentation to improve robustness without extra data/deps.
                xs.append(np.clip(arr * 0.92, 0.0, 1.0).reshape(-1))
                ys.append(int(d))
                xs.append(np.clip(arr * 1.08, 0.0, 1.0).reshape(-1))
                ys.append(int(d))
        if len(xs) < 40:
            return None
        X = np.asarray(xs, dtype=np.float32)
        y = np.asarray(ys, dtype=np.int32)
        y_oh = np.zeros((len(y), 10), dtype=np.float32)
        y_oh[np.arange(len(y)), y] = 1.0

        mlp = cv2.ml.ANN_MLP_create()
        mlp.setLayerSizes(np.array([X.shape[1], 64, 32, 10], dtype=np.int32))
        mlp.setActivationFunction(cv2.ml.ANN_MLP_SIGMOID_SYM, 1.0, 1.0)
        mlp.setTrainMethod(cv2.ml.ANN_MLP_BACKPROP, 0.001, 0.1)
        mlp.setTermCriteria((cv2.TERM_CRITERIA_MAX_ITER | cv2.TERM_CRITERIA_EPS, 400, 1e-4))
        ok = mlp.train(X, cv2.ml.ROW_SAMPLE, y_oh)
        return mlp if ok else None

    def _cosine(self, a, b) -> float:
        import numpy as np

        a1 = a.reshape(-1).astype("float32")
        b1 = b.reshape(-1).astype("float32")
        den = (np.linalg.norm(a1) * np.linalg.norm(b1)) + 1e-8
        return float(np.dot(a1, b1) / den)

    def _hud_descriptor(self, frame):
        try:
            import cv2
        except Exception:
            return None
        if frame is None:
            return None
        h, w = frame.shape[:2]
        x0 = int(w * 0.43)
        y0 = int(h * 0.00)
        ww = int(w * 0.14)
        hh = int(h * 0.065)
        x0 = max(0, min(x0, w - 1))
        y0 = max(0, min(y0, h - 1))
        ww = max(1, min(ww, w - x0))
        hh = max(1, min(hh, h - y0))
        roi = frame[y0 : y0 + hh, x0 : x0 + ww]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, (96, 24), interpolation=cv2.INTER_AREA)
        return gray.astype("float32") / 255.0

    def _match_learning_reference(self, frame) -> tuple[int, int, int] | None:
        if not self._learning_refs:
            return None
        q = self._hud_descriptor(frame)
        if q is None:
            return None
        best = None
        best_sim = -1.0
        for desc, r, d, t in self._learning_refs:
            sim = self._cosine(q, desc)
            if sim > best_sim:
                best_sim = sim
                best = (r, d, t)
        if best is None:
            return None
        # Very strict threshold to avoid accidental borrowing from "similar but different" frames.
        if best_sim < 0.985:
            return None
        return best

    def _stabilize(self, current: HudState, previous_state: dict[str, Any]) -> HudState:
        prev_gc = _safe_int(previous_state.get("game_clock_sec"))
        prev_r = _safe_int(previous_state.get("score_radiant"))
        prev_d = _safe_int(previous_state.get("score_dire"))
        prev_seek = _safe_float(previous_state.get("_playback_seek_sec"))
        cur_seek = _safe_float(previous_state.get("_current_playback_seek_sec"))
        seek_jump = (
            abs(float(cur_seek) - float(prev_seek))
            if prev_seek is not None and cur_seek is not None
            else 0.0
        )
        # When user seeks/scrubs, allow large HUD jumps and avoid "sticking" to previous values.
        clamp_enabled = seek_jump <= 3.0
        if clamp_enabled and prev_gc is not None and prev_gc >= 0 and current.game_clock_sec >= 0:
            if abs(int(current.game_clock_sec) - int(prev_gc)) > 45:
                current.game_clock_sec = int(prev_gc)
        if clamp_enabled and prev_r is not None and prev_r >= 0 and current.score_radiant >= 0:
            if abs(int(current.score_radiant) - int(prev_r)) > 4:
                current.score_radiant = int(prev_r)
        if clamp_enabled and prev_d is not None and prev_d >= 0 and current.score_dire >= 0:
            if abs(int(current.score_dire) - int(prev_d)) > 4:
                current.score_dire = int(prev_d)
        if current.game_clock_sec < 0 or current.game_clock_sec > DOTA2_MAX_CLOCK_SEC:
            current.game_clock_sec = -1
        if current.score_radiant < 0 or current.score_radiant > 150:
            current.score_radiant = -1
        if current.score_dire < 0 or current.score_dire > 150:
            current.score_dire = -1
        return current


_READER = Dota2HudReader()


def get_dota2_hud_reader() -> Dota2HudReader:
    return _READER







