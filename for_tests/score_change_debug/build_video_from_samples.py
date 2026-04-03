from __future__ import annotations

from pathlib import Path
import cv2

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "input_samples"
OUT_DIR = ROOT / "generated"
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT_VIDEO = OUT_DIR / "score_samples_seq.mp4"


def main() -> None:
    files = sorted([p for p in SAMPLES.glob("*.png")])
    if not files:
        raise SystemExit("No PNG samples found")

    first = cv2.imread(str(files[0]), cv2.IMREAD_COLOR)
    if first is None:
        raise SystemExit("Cannot read first sample")

    # Normalize all frames to same ROI size.
    first = cv2.resize(first, (40, 24), interpolation=cv2.INTER_AREA)
    h, w = first.shape[:2]

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(OUT_VIDEO), fourcc, 2.0, (w, h))
    if not writer.isOpened():
        raise SystemExit("Cannot open VideoWriter")

    frame_count = 0
    for p in files:
        img = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if img is None:
            continue
        img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
        writer.write(img)
        frame_count += 1

    writer.release()
    print(f"video={OUT_VIDEO}")
    print(f"frames={frame_count} size={w}x{h} fps=2.0")


if __name__ == "__main__":
    main()
