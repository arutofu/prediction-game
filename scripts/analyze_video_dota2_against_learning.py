import argparse
import re
import sys
from pathlib import Path
from typing import Any


def parse_learning_readme(readme_text: str) -> dict[int, dict[str, int]]:
    # Example block:
    # - screenshot 1{
    #     expected time: 3:44;
    #     expected deathsCount: 1:0;
    #     ...
    # }
    expected: dict[int, dict[str, int]] = {}
    pat = re.compile(r"- screenshot (\d+)\{(?P<body>.*?)\n\}", re.S)
    for m in pat.finditer(readme_text):
        idx = int(m.group(1))
        body = m.group("body")

        tm = re.search(r"expected time:\s*([0-9]{1,2}):([0-9]{2})\s*;", body)
        dc = re.search(r"expected deathsCount:\s*([0-9]+):([0-9]+)\s*;", body)
        if not tm or not dc:
            continue
        mm = int(tm.group(1))
        ss = int(tm.group(2))
        rad = int(dc.group(1))
        dire = int(dc.group(2))
        expected[idx] = {"time_sec": mm * 60 + ss, "rad": rad, "dire": dire}
    return expected


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", default="e:/Work/Test/ai-game/local_video/video_dota2.mp4")
    parser.add_argument("--step", type=float, default=40.0, help="sampling step (video seconds)")
    parser.add_argument("--max-samples", type=int, default=60)
    parser.add_argument("--refine-window", type=float, default=20.0, help="refine +/- window around best match")
    parser.add_argument("--refine-step", type=float, default=2.0, help="refine step (video seconds)")
    args = parser.parse_args()

    repo = Path(__file__).resolve().parent.parent
    learning = repo / "learning"
    readme = learning / "README.md"
    if not readme.is_file():
        raise SystemExit(f"Missing {readme}")

    expected = parse_learning_readme(readme.read_text(encoding="utf-8"))
    if not expected:
        raise SystemExit("No expected blocks parsed from learning/README.md")

    sys.path.insert(0, str(repo / "backend"))
    import app.services as s  # type: ignore

    # Ensure templates are preloaded for CV timer classifier.
    s.reset_timer_digit_templates()
    preload_info = s.preload_timer_templates_from_learning()
    print("preload:", preload_info)

    video_path = Path(args.video)
    if not video_path.is_file():
        raise SystemExit(f"Missing video: {video_path}")

    dur = s.ffprobe_duration_seconds(str(video_path))
    if not dur or dur <= 0:
        raise SystemExit("Could not read video duration via ffprobe_duration_seconds")
    print("video duration:", dur)

    step = float(args.step)
    max_samples = int(args.max_samples)
    refine_window = float(args.refine_window)
    refine_step = float(args.refine_step)

    samples: list[dict[str, Any]] = []
    sample_times: list[float] = []
    t = 0.0
    while t <= dur and len(sample_times) < max_samples:
        sample_times.append(t)
        t += step

    def extract_at(tv: float) -> dict[str, Any] | None:
        # Extract a frame from a local file at video timestamp tv (seconds).
        frame = s.extract_frame_from_local_file(str(video_path), int(tv))
        if not frame:
            return None
        # Timer: prefer digit templates (CV).
        timer_digit = None
        try:
            timer_digit = s._dota2_timer_from_digit_classifier(frame, s.os.getenv("OLLAMA_VISION_MODEL", "llava"))  # type: ignore[attr-defined]
        except Exception:
            timer_digit = None
        # Timer: rapidocr-only.
        timer_rapid = s._dota2_timer_from_center_rapidocr(frame)
        # Kills: rapidocr.
        st = s._dota2_state_from_rapidocr(frame)
        return {
            "t_video": tv,
            "timer_digit": timer_digit,
            "timer_rapidocr": timer_rapid,
            "rad": st.get("score_radiant"),
            "dire": st.get("score_dire"),
            "frame_bytes": frame,
        }

    print(f"sampling {len(sample_times)} frames with step={step}s ...")
    for i, tv in enumerate(sample_times, start=1):
        row = extract_at(tv)
        if row:
            # Avoid storing big frame bytes in memory.
            row.pop("frame_bytes", None)
            samples.append(row)
        if i % 5 == 0:
            print("progress:", i, "/", len(sample_times))

    if not samples:
        raise SystemExit("No successful extractions from video frames")

    # For each expected screenshot time, find best match among coarse samples, then refine.
    for idx, exp in sorted(expected.items()):
        target = exp["time_sec"]
        best = None
        for row in samples:
            td = row.get("timer_digit")
            tr = row.get("timer_rapidocr")
            # prefer digit timer for matching; fallback to rapidocr if digit missing.
            chosen = td if isinstance(td, int) else tr
            if chosen is None:
                continue
            err = abs(int(chosen) - target)
            if best is None or err < best["err"]:
                best = {"idx": idx, "target": target, "err": err, "row": row, "chosen": chosen}

        if best is None:
            print(f"shot {idx}: no matchable timer at coarse sampling")
            continue

        best_t = float(best["row"]["t_video"])
        # Refine around best_t.
        best_ref = best
        tt = best_t - refine_window
        while tt <= best_t + refine_window and tt <= dur:
            if tt < 0:
                tt += refine_step
                continue
            row = extract_at(tt)
            if not row:
                tt += refine_step
                continue
            timer_digit = row.get("timer_digit")
            timer_rapid = row.get("timer_rapidocr")
            chosen = timer_digit if isinstance(timer_digit, int) else timer_rapid
            if chosen is None:
                tt += refine_step
                continue
            err = abs(int(chosen) - target)
            if err < best_ref["err"]:
                best_ref = {"idx": idx, "target": target, "err": err, "row": row, "chosen": chosen}
            tt += refine_step

        row = best_ref["row"]
        chosen = best_ref["chosen"]
        rad_ok = (row.get("rad") == exp["rad"])
        dire_ok = (row.get("dire") == exp["dire"])
        print(
            f"shot {idx}: expected_time={target}s exp_rad={exp['rad']} exp_dire={exp['dire']} | "
            f"best_video_t={row['t_video']:.1f}s chosen_timer={chosen} err={best_ref['err']}s | "
            f"rad_extr={row.get('rad')} dire_extr={row.get('dire')} | "
            f"kills_match={rad_ok and dire_ok}"
        )


if __name__ == "__main__":
    main()

