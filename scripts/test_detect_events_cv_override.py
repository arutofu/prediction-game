import argparse
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", default="e:/Work/Test/ai-game/local_video/video_dota2.mp4")
    parser.add_argument("--t", type=float, default=509.8)
    args = parser.parse_args()

    repo = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo / "backend"))
    import app.services as s  # type: ignore

    t_int = int(args.t)
    # Ensure templates are ready for digit classifier.
    s.reset_timer_digit_templates()
    s.preload_timer_templates_from_learning()

    frame = s.extract_frame_from_local_file(args.video, t_int)
    if not frame:
        raise SystemExit(f"frame extraction failed at t={t_int}")

    cv_timer_digit = s._dota2_timer_from_digit_classifier(frame, s.os.getenv("OLLAMA_VISION_MODEL", "llava"))  # type: ignore[attr-defined]
    cv_timer_rapid = s._dota2_timer_from_center_rapidocr(frame)
    print("cv_timer_digit:", cv_timer_digit, "cv_timer_rapid:", cv_timer_rapid)

    cur, changes, status = s.detect_events_from_frame_with_ollama(frame_bytes=frame, discipline="dota2", previous_state={})
    print("detect status:", status)
    print("detect current_state:", cur)
    print("changes_count:", len(changes))


if __name__ == "__main__":
    main()

