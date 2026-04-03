from __future__ import annotations

from pathlib import Path
from datetime import datetime
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "input_samples"
LOGS = ROOT / "logs"
LOGS.mkdir(parents=True, exist_ok=True)


def mask_features(img: np.ndarray) -> dict:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    # near-white full-score mask
    m_hsv = cv2.inRange(hsv, (0, 0, 245), (180, 22, 255))
    m = (m_hsv > 0).astype("uint8")
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))

    ratio = float(m.mean())
    cnt = int(m.sum())
    ys, xs = np.where(m > 0)
    if len(xs) > 0:
        cx = float(xs.mean())
        cy = float(ys.mean())
    else:
        cx, cy = -1.0, -1.0

    b16 = cv2.resize((m * 255), (16, 16), interpolation=cv2.INTER_AREA)
    b16u = (b16 >= 96).astype("uint8")
    bits = b16u.reshape(-1)
    h = 0
    for b in bits.tolist():
        h = (h << 1) | int(b)

    col_prof = b16u.sum(axis=0).astype(np.int16)
    row_prof = b16u.sum(axis=1).astype(np.int16)

    return {
        "mask": m,
        "ratio": ratio,
        "count": cnt,
        "cx": cx,
        "cy": cy,
        "hash": int(h),
        "col": col_prof,
        "row": row_prof,
    }


def profile_delta(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def compare(prev: dict, cur: dict) -> dict:
    xor = np.bitwise_xor(prev["mask"], cur["mask"])
    xor_ratio = float(xor.mean())
    hdist = int((int(prev["hash"]) ^ int(cur["hash"])).bit_count())
    if prev["cx"] >= 0 and cur["cx"] >= 0:
        cshift = abs(cur["cx"] - prev["cx"]) + abs(cur["cy"] - prev["cy"])
    else:
        cshift = 0.0
    dp = profile_delta(prev["col"], cur["col"]) + profile_delta(prev["row"], cur["row"])

    changed = bool(cur["ratio"] >= 0.010 and xor_ratio >= 0.015 and (cshift >= 0.60 or dp >= 1.20))
    return {
        "xor_ratio": xor_ratio,
        "hdist": hdist,
        "center_shift": cshift,
        "profile_delta": dp,
        "changed": changed,
    }


def main() -> None:
    files = sorted([p for p in SAMPLES.glob("*.png")])
    if len(files) < 2:
        print("Need at least 2 samples in input_samples/")
        return

    lines = []
    lines.append(f"samples={len(files)}")
    feats = []
    for p in files:
        img = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if img is None:
            continue
        # normalize to score ROI geometry used in pipeline
        img = cv2.resize(img, (40, 24), interpolation=cv2.INTER_AREA)
        f = mask_features(img)
        feats.append((p.name, f))
        lines.append(f"{p.name}: ratio={f['ratio']:.4f} count={f['count']} cx={f['cx']:.2f} cy={f['cy']:.2f} hash={f['hash']}")

    lines.append("\n-- pairwise transitions --")
    for i in range(1, len(feats)):
        n0, f0 = feats[i - 1]
        n1, f1 = feats[i]
        c = compare(f0, f1)
        lines.append(
            f"{n0} -> {n1}: changed={int(c['changed'])} xor={c['xor_ratio']:.4f} hdist={c['hdist']} "
            f"shift={c['center_shift']:.2f} dp={c['profile_delta']:.2f}"
        )

    out = "\n".join(lines)
    print(out)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    (LOGS / f"score_change_debug_{ts}.log").write_text(out, encoding="utf-8")


if __name__ == "__main__":
    main()
