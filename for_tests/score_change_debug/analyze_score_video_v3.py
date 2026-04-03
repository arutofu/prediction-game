from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
VIDEO = ROOT / "generated" / "score_samples_seq.mp4"
LOGS = ROOT / "logs"
LOGS.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class Config:
    strict_v: int
    strict_s: int
    fallback_v: int
    fallback_s: int
    dyn_pctl: int
    dyn_s: int
    min_count: int
    min_ratio: float
    hdist_t: int
    dp_t: float
    xor_t: float
    shift_t: float


def build_mask(img: np.ndarray, cfg: Config, *, strict: bool) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    if strict:
        m = ((v >= cfg.strict_v) & (s <= cfg.strict_s)).astype("uint8")
    else:
        base = ((v >= cfg.fallback_v) & (s <= cfg.fallback_s)).astype("uint8")
        v_thr = max(cfg.fallback_v, int(np.percentile(v, cfg.dyn_pctl)))
        dyn = ((v >= v_thr) & (s <= cfg.dyn_s)).astype("uint8")
        m = np.maximum(base, dyn)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return m


def features(mask: np.ndarray) -> dict:
    ratio = float(mask.mean())
    cnt = int(mask.sum())
    ys, xs = np.where(mask > 0)
    cx = float(xs.mean()) if len(xs) else -1.0
    cy = float(ys.mean()) if len(ys) else -1.0

    b16 = cv2.resize((mask * 255), (16, 16), interpolation=cv2.INTER_AREA)
    b16u = (b16 >= 96).astype("uint8")
    h = 0
    for b in b16u.reshape(-1).tolist():
        h = (h << 1) | int(b)
    col = b16u.sum(axis=0).astype(np.int16)
    row = b16u.sum(axis=1).astype(np.int16)
    return {"mask": mask, "ratio": ratio, "count": cnt, "cx": cx, "cy": cy, "hash": int(h), "col": col, "row": row}


def pair_metrics(a: dict, b: dict) -> dict:
    xor = np.bitwise_xor(a["mask"], b["mask"])
    xor_ratio = float(xor.mean())
    hdist = int((int(a["hash"]) ^ int(b["hash"])).bit_count())
    shift = abs(b["cx"] - a["cx"]) + abs(b["cy"] - a["cy"]) if a["cx"] >= 0 and b["cx"] >= 0 else 0.0
    dp = float(np.abs(a["col"] - b["col"]).mean()) + float(np.abs(a["row"] - b["row"]).mean())
    return {"xor": xor_ratio, "hdist": hdist, "shift": shift, "dp": dp}


def run_cfg(cfg: Config) -> tuple[float, list[str]]:
    cap = cv2.VideoCapture(str(VIDEO))
    frames = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        fr = cv2.resize(fr, (40, 24), interpolation=cv2.INTER_AREA)
        f_strict = features(build_mask(fr, cfg, strict=True))
        f = f_strict if f_strict["count"] >= cfg.min_count else features(build_mask(fr, cfg, strict=False))
        frames.append(f)
    cap.release()

    lines = []
    total = max(0, len(frames) - 1)
    changed_ok = 0
    for i in range(1, len(frames)):
        a, b = frames[i - 1], frames[i]
        valid = bool(a["count"] >= cfg.min_count and b["count"] >= cfg.min_count and a["ratio"] >= cfg.min_ratio and b["ratio"] >= cfg.min_ratio)
        if not valid:
            lines.append(f"t{i}: no_data ca={a['count']} cb={b['count']} ra={a['ratio']:.4f} rb={b['ratio']:.4f}")
            continue
        m = pair_metrics(a, b)
        changed = bool((m["hdist"] >= cfg.hdist_t and m["dp"] >= cfg.dp_t) or (m["xor"] >= cfg.xor_t and m["shift"] >= cfg.shift_t))
        changed_ok += int(changed)
        lines.append(f"t{i}: changed={int(changed)} h={m['hdist']} dp={m['dp']:.2f} xor={m['xor']:.4f} sh={m['shift']:.2f}")

    score = (changed_ok / total) if total > 0 else 0.0
    return score, lines


def sweep() -> tuple[Config, float, list[str]]:
    configs: list[Config] = []
    for min_count in (3, 4, 5, 6, 7, 8):
        for min_ratio in (0.004, 0.006, 0.008):
            for hdist_t in (6, 7, 8):
                for dp_t in (0.70, 0.80, 0.90):
                    cfg = Config(
                        strict_v=250,
                        strict_s=18,
                        fallback_v=242,
                        fallback_s=28,
                        dyn_pctl=88,
                        dyn_s=70,
                        min_count=min_count,
                        min_ratio=min_ratio,
                        hdist_t=hdist_t,
                        dp_t=dp_t,
                        xor_t=0.018,
                        shift_t=1.8,
                    )
                    configs.append(cfg)
    best_cfg = configs[0]
    best_score = -1.0
    best_lines: list[str] = []
    for cfg in configs:
        sc, lines = run_cfg(cfg)
        if sc > best_score:
            best_score = sc
            best_cfg = cfg
            best_lines = lines
    return best_cfg, best_score, best_lines


def main() -> None:
    if not VIDEO.exists():
        raise SystemExit(f"Video not found: {VIDEO}")
    best_cfg, best_score, lines = sweep()
    out_lines = [
        f"best_score={best_score:.3f}",
        f"best_cfg={best_cfg}",
        "-- transitions --",
        *lines,
    ]
    out = "\n".join(out_lines)
    print(out)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    (LOGS / f"score_video_debug_v3_{ts}.log").write_text(out, encoding="utf-8")


if __name__ == "__main__":
    main()

