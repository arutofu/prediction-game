import argparse
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", default="e:/Work/Test/ai-game/local_video/video_dota2.mp4")
    parser.add_argument("--times", default="361.1,392.1,509.8,1008.9,1206.4")
    parser.add_argument("--out", default="e:/Work/Test/ai-game/learning/tmp_debug_timer")
    args = parser.parse_args()

    repo = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo / "backend"))
    import app.services as s  # type: ignore

    video_path = Path(args.video)
    if not video_path.is_file():
        raise SystemExit(f"Missing video: {video_path}")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Ensure CV templates are preloaded.
    s.reset_timer_digit_templates()
    preload_info = s.preload_timer_templates_from_learning()
    print("preload:", preload_info)

    times = [float(x.strip()) for x in args.times.split(",") if x.strip()]
    print("times:", times)

    try:
        import cv2
        import numpy as np
    except Exception as e:
        raise SystemExit(f"Need cv2/numpy installed: {e}")

    for i, tv in enumerate(times, start=1):
        t_int = int(tv)
        frame = s.extract_frame_from_local_file(str(video_path), t_int)
        if not frame:
            print(f"[t={tv:.1f}] extract_frame FAILED")
            continue

        # Decode for saving ROI.
        img = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            print(f"[t={tv:.1f}] decode FAILED")
            continue

        h0, w0 = img.shape[:2]
        x0 = int(w0 * 0.20)
        y0 = 0
        ww = int(w0 * 0.60)
        hh = int(h0 * 0.28)
        x0 = max(0, min(x0, w0 - 1))
        y0 = max(0, min(y0, h0 - 1))
        ww = max(1, min(ww, w0 - x0))
        hh = max(1, min(hh, h0 - y0))
        roi = img[y0 : y0 + hh, x0 : x0 + ww]
        target_w = 3200
        scale = target_w / max(1, roi.shape[1])
        roi_r = cv2.resize(roi, (target_w, int(roi.shape[0] * scale)), interpolation=cv2.INTER_LANCZOS4)

        roi_path = out_dir / f"t{i}_{t_int}s_roi.png"
        cv2.imwrite(str(roi_path), roi_r)

        # Digit extraction / classification
        extracted = s._timer_extract_digit_images(frame)
        timer_digit = s._dota2_timer_from_digit_classifier(frame, s.os.getenv("OLLAMA_VISION_MODEL", "llava"))  # type: ignore[attr-defined]
        timer_rapid = s._dota2_timer_from_center_rapidocr(frame)
        hud_state = s._dota2_state_from_rapidocr(frame)

        print(
            f"[t={tv:.1f}] timer_digit={timer_digit} timer_rapid={timer_rapid} "
            f"hud_timer={hud_state.get('game_clock_sec')} rad_kills={hud_state.get('score_radiant')} dire_kills={hud_state.get('score_dire')}"
        )
        if extracted is None:
            print(f"  digit_extract: None")
            continue
        digit_imgs, left_digit_count = extracted
        print(f"  digit_extract: patches={len(digit_imgs)} left_digit_count={left_digit_count}")

        # Save digit patches montage.
        canvas = np.ones((28, 28 * max(1, len(digit_imgs))), dtype=np.uint8) * 255
        for di, patch in enumerate(digit_imgs):
            patch8 = np.clip(patch * 255.0, 0, 255).astype("uint8")
            # patch is grayscale; ensure shape 28x28.
            patch8 = patch8.reshape(28, 28)
            x = di * 28
            canvas[:, x : x + 28] = patch8
        mont_path = out_dir / f"t{i}_{t_int}s_digits_montage.png"
        cv2.imwrite(str(mont_path), canvas)

    print("Saved debug images to:", out_dir)


if __name__ == "__main__":
    main()

