from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "input_samples"
LOGS = ROOT / "logs"
LOGS.mkdir(parents=True, exist_ok=True)


def _build_mask(img: np.ndarray, *, strict: bool) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    if strict:
        # Strict anchor mask: almost pure white
        m_hsv = cv2.inRange(hsv, (0, 0, 250), (180, 18, 255))
    else:
        # Fallback mask: near-white, still neutral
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


def _profile_delta(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def _pair_metrics(prev: dict, cur: dict) -> dict:
    xor = np.bitwise_xor(prev["mask"], cur["mask"])
    xor_ratio = float(xor.mean())
    hdist = int((int(prev["hash"]) ^ int(cur["hash"])).bit_count())

    if prev["cx"] >= 0 and cur["cx"] >= 0:
        cshift = abs(cur["cx"] - prev["cx"]) + abs(cur["cy"] - prev["cy"])
    else:
        cshift = 0.0

    dp = _profile_delta(prev["col"], cur["col"]) + _profile_delta(prev["row"], cur["row"])
    base = max(prev["ratio"], cur["ratio"], 1e-6)
    xor_norm = xor_ratio / base

    return {
        "xor_ratio": xor_ratio,
        "xor_norm": xor_norm,
        "hdist": hdist,
        "center_shift": cshift,
        "profile_delta": dp,
    }


def _is_valid(f: dict) -> bool:
    return bool(f["count"] >= 8 and f["ratio"] >= 0.008)


def _candidate_changed(metrics: dict, prev: dict, cur: dict) -> bool:
    # Quality-adaptive gating: looser when both masks are rich, stricter when sparse.
    rich = bool(min(prev["count"], cur["count"]) >= 20)
    if rich:
        return bool(
            (metrics["hdist"] >= 7 and metrics["profile_delta"] >= 0.80)
            or (metrics["xor_ratio"] >= 0.016 and metrics["center_shift"] >= 1.8)
            or (metrics["xor_norm"] >= 0.75 and metrics["hdist"] >= 6)
        )
    return bool(
        (metrics["hdist"] >= 8 and metrics["profile_delta"] >= 0.90)
        or (metrics["xor_ratio"] >= 0.020 and metrics["center_shift"] >= 2.1)
        or (metrics["xor_norm"] >= 0.95 and metrics["hdist"] >= 7)
    )


def _label_transition(prev: dict, cur: dict) -> tuple[str, dict]:
    if not _is_valid(prev) or not _is_valid(cur):
        return "no_data", {
            "xor_ratio": 0.0,
            "xor_norm": 0.0,
            "hdist": 0,
            "center_shift": 0.0,
            "profile_delta": 0.0,
        }
    m = _pair_metrics(prev, cur)
    changed = _candidate_changed(m, prev, cur)
    return ("changed" if changed else "no_change"), m


def main() -> None:
    files = sorted([p for p in SAMPLES.glob("*.png")])
    if len(files) < 2:
        print("Need at least 2 samples in input_samples/")
        return

    lines: list[str] = []
    lines.append(f"samples={len(files)}")

    feats: list[tuple[str, dict]] = []
    for p in files:
        img = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if img is None:
            continue
        img = cv2.resize(img, (40, 24), interpolation=cv2.INTER_AREA)

        strict = _build_mask(img, strict=True)
        strict_f = _mask_features(strict)

        if strict_f["count"] >= 8:
            used = "strict"
            f = strict_f
        else:
            fb = _build_mask(img, strict=False)
            f = _mask_features(fb)
            used = "fallback"

        feats.append((p.name, f))
        lines.append(
            f"{p.name}: mode={used} ratio={f['ratio']:.4f} count={f['count']} cx={f['cx']:.2f} cy={f['cy']:.2f} hash={f['hash']}"
        )

    # Pairwise labels
    lines.append("\n-- pairwise transitions (3-state) --")
    pair_labels: list[str] = []
    pair_metrics: list[dict] = []
    for i in range(1, len(feats)):
        n0, f0 = feats[i - 1]
        n1, f1 = feats[i]
        label, m = _label_transition(f0, f1)
        pair_labels.append(label)
        pair_metrics.append(m)
        lines.append(
            f"{n0} -> {n1}: label={label} xor={m['xor_ratio']:.4f} xorN={m['xor_norm']:.2f} "
            f"hdist={m['hdist']} shift={m['center_shift']:.2f} dp={m['profile_delta']:.2f}"
        )

    # Temporal vote over valid pair-labels (2 changed out of last 3 valid transitions)
    lines.append("\n-- temporal voting (2/3 valid transitions) --")
    win: deque[str] = deque(maxlen=3)
    emits = 0
    for i, label in enumerate(pair_labels, start=1):
        if label != "no_data":
            win.append(label)
        changed_votes = sum(1 for x in win if x == "changed")
        valid_votes = len(win)
        emit = bool(valid_votes >= 2 and changed_votes >= 2)
        if emit:
            emits += 1
        lines.append(f"t{i}: label={label} window={list(win)} emit={int(emit)}")

    counts = {
        "changed": sum(1 for x in pair_labels if x == "changed"),
        "no_change": sum(1 for x in pair_labels if x == "no_change"),
        "no_data": sum(1 for x in pair_labels if x == "no_data"),
    }
    lines.append("\n-- summary --")
    lines.append(str(counts))
    lines.append(f"temporal_emits={emits}")

    out = "\n".join(lines)
    print(out)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    (LOGS / f"score_change_debug_v2_{ts}.log").write_text(out, encoding="utf-8")


if __name__ == "__main__":
    main()
