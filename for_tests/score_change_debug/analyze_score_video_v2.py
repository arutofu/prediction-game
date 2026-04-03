from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
VIDEO = ROOT / "generated" / "score_samples_seq.mp4"
LOGS = ROOT / "logs"
LOGS.mkdir(parents=True, exist_ok=True)


def _build_mask(img: np.ndarray, *, strict: bool) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    if strict:
        m_hsv = cv2.inRange(hsv, (0, 0, 250), (180, 18, 255))
    else:
        m_hsv = cv2.inRange(hsv, (0, 0, 245), (180, 25, 255))
    m = (m_hsv > 0).astype("uint8")
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return m


def _mask_features(mask: np.ndarray) -> dict:
    ratio = float(mask.mean())
    cnt = int(mask.sum())
    ys, xs = np.where(mask > 0)
    if len(xs) > 0:
        cx = float(xs.mean())
        cy = float(ys.mean())
    else:
        cx, cy = -1.0, -1.0

    b16 = cv2.resize((mask * 255), (16, 16), interpolation=cv2.INTER_AREA)
    b16u = (b16 >= 96).astype("uint8")
    bits = b16u.reshape(-1)
    h = 0
    for b in bits.tolist():
        h = (h << 1) | int(b)

    col_prof = b16u.sum(axis=0).astype(np.int16)
    row_prof = b16u.sum(axis=1).astype(np.int16)
    return {
        "mask": mask,
        "ratio": ratio,
        "count": cnt,
        "cx": cx,
        "cy": cy,
        "hash": int(h),
        "col": col_prof,
        "row": row_prof,
    }


def _pair_metrics(prev: dict, cur: dict) -> dict:
    xor = np.bitwise_xor(prev["mask"], cur["mask"])
    xor_ratio = float(xor.mean())
    hdist = int((int(prev["hash"]) ^ int(cur["hash"])).bit_count())
    if prev["cx"] >= 0 and cur["cx"] >= 0:
        shift = abs(cur["cx"] - prev["cx"]) + abs(cur["cy"] - prev["cy"])
    else:
        shift = 0.0
    dp = float(np.abs(prev["col"] - cur["col"]).mean()) + float(np.abs(prev["row"] - cur["row"]).mean())
    base = max(prev["ratio"], cur["ratio"], 1e-6)
    xor_norm = xor_ratio / base
    return {"xor_ratio": xor_ratio, "xor_norm": xor_norm, "hdist": hdist, "shift": shift, "dp": dp}


def _is_valid(f: dict) -> bool:
    return bool(f["count"] >= 8 and f["ratio"] >= 0.008)


def _changed(m: dict, prev: dict, cur: dict) -> bool:
    rich = bool(min(prev["count"], cur["count"]) >= 20)
    if rich:
        return bool((m["hdist"] >= 7 and m["dp"] >= 0.80) or (m["xor_ratio"] >= 0.016 and m["shift"] >= 1.8) or (m["xor_norm"] >= 0.75 and m["hdist"] >= 6))
    return bool((m["hdist"] >= 8 and m["dp"] >= 0.90) or (m["xor_ratio"] >= 0.020 and m["shift"] >= 2.1) or (m["xor_norm"] >= 0.95 and m["hdist"] >= 7))


def main() -> None:
    if not VIDEO.exists():
        raise SystemExit(f"Video not found: {VIDEO}")

    cap = cv2.VideoCapture(str(VIDEO))
    if not cap.isOpened():
        raise SystemExit("Cannot open video")

    feats: list[dict] = []
    lines: list[str] = []
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        idx += 1
        frame = cv2.resize(frame, (40, 24), interpolation=cv2.INTER_AREA)
        strict = _mask_features(_build_mask(frame, strict=True))
        if strict["count"] >= 8:
            used = "strict"
            f = strict
        else:
            used = "fallback"
            f = _mask_features(_build_mask(frame, strict=False))
        feats.append(f)
        lines.append(f"frame#{idx}: mode={used} ratio={f['ratio']:.4f} count={f['count']} cx={f['cx']:.2f} cy={f['cy']:.2f} hash={f['hash']}")

    cap.release()

    labels: list[str] = []
    lines.append("\n-- pairwise transitions --")
    for i in range(1, len(feats)):
        p, c = feats[i - 1], feats[i]
        if not _is_valid(p) or not _is_valid(c):
            label = "no_data"
            m = {"xor_ratio": 0.0, "xor_norm": 0.0, "hdist": 0, "shift": 0.0, "dp": 0.0}
        else:
            m = _pair_metrics(p, c)
            label = "changed" if _changed(m, p, c) else "no_change"
        labels.append(label)
        lines.append(f"frame#{i} -> frame#{i+1}: label={label} xor={m['xor_ratio']:.4f} xorN={m['xor_norm']:.2f} hdist={m['hdist']} shift={m['shift']:.2f} dp={m['dp']:.2f}")

    lines.append("\n-- temporal voting (2/3 valid) --")
    win: deque[str] = deque(maxlen=3)
    emits = 0
    for i, lb in enumerate(labels, start=1):
        if lb != "no_data":
            win.append(lb)
        emit = len(win) >= 2 and sum(1 for x in win if x == "changed") >= 2
        emits += int(emit)
        lines.append(f"t{i}: label={lb} window={list(win)} emit={int(emit)}")

    counts = {"changed": labels.count("changed"), "no_change": labels.count("no_change"), "no_data": labels.count("no_data")}
    lines.append("\n-- summary --")
    lines.append(str(counts))
    lines.append(f"temporal_emits={emits}")

    out = "\n".join(lines)
    print(out)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    (LOGS / f"score_video_debug_v2_{ts}.log").write_text(out, encoding="utf-8")


if __name__ == "__main__":
    main()
