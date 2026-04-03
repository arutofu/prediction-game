from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Event:
    t_sec: float
    side: str


def parse_times(raw: str) -> list[float]:
    vals: list[float] = []
    for x in raw.split(","):
        x = x.strip()
        if not x:
            continue
        vals.append(float(x))
    return sorted(vals)


def parse_learning_events(readme_text: str) -> list[Event]:
    header = "## Dota2 ../local_video/video_dota2.mp4."
    i = readme_text.find(header)
    if i < 0:
        return []
    tail = readme_text[i:]
    j = tail.find("\n## ", 1)
    section = tail if j < 0 else tail[:j]
    pat = re.compile(
        r"- videoTime\s+([0-9]{2}:[0-9]{2})\{\s*"
        r"expected time:\s*([0-9]{1,2}:[0-9]{2})\s*;\s*"
        r"expected deathsCount:\s*([0-9]+):([0-9]+)\s*;",
        re.S,
    )
    out: list[Event] = []
    prev_l: int | None = None
    prev_r: int | None = None
    for m in pat.finditer(section):
        tv_mm, tv_ss = m.group(1).split(":")
        t_sec = int(tv_mm) * 60 + int(tv_ss)
        l = int(m.group(3))
        r = int(m.group(4))
        if prev_l is not None and (l != prev_l or r != prev_r):
            out.append(Event(t_sec=float(t_sec), side="unknown"))
        prev_l, prev_r = l, r
    return out


def parse_splice_windows(readme_text: str) -> list[tuple[float, float]]:
    i = readme_text.find("## Dota2 ../local_video/video_dota2.mp4.")
    if i < 0:
        return []
    line = ""
    for ln in readme_text[i:].splitlines():
        if ln.startswith("## Dota2 ../local_video/video_dota2.mp4."):
            line = ln
            break
    pairs = re.findall(r"([0-9]{2}:[0-9]{2})-([0-9]{2}:[0-9]{2})", line)
    out: list[tuple[float, float]] = []
    for a, b in pairs:
        am, ass = a.split(":")
        bm, bss = b.split(":")
        out.append((float(int(am) * 60 + int(ass)), float(int(bm) * 60 + int(bss))))
    return out


def in_any_window(t: float, centers: list[float], tol: float) -> bool:
    for c in centers:
        if abs(float(t) - float(c)) <= tol:
            return True
    return False


def in_splice(t: float, splices: list[tuple[float, float]]) -> bool:
    return any(float(a) <= float(t) <= float(b) for a, b in splices)


def match_expected(
    expected_events: list[Event],
    detected: list[Event],
    tol_sec: float,
) -> tuple[list[dict[str, Any]], list[Event], list[Event]]:
    used = [False] * len(detected)
    matches: list[dict[str, Any]] = []
    misses: list[Event] = []
    for exp in expected_events:
        best_i = -1
        best_dt = 1e9
        for i, ev in enumerate(detected):
            if used[i]:
                continue
            if exp.side != "unknown" and ev.side != exp.side:
                continue
            dt = abs(ev.t_sec - exp.t_sec)
            if dt <= tol_sec and dt < best_dt:
                best_dt = dt
                best_i = i
        if best_i >= 0:
            used[best_i] = True
            matches.append(
                {
                    "expected_t_sec": exp.t_sec,
                    "detected_t_sec": detected[best_i].t_sec,
                    "abs_error_sec": round(best_dt, 3),
                    "side": exp.side,
                }
            )
        else:
            misses.append(exp)
    extras = [ev for i, ev in enumerate(detected) if not used[i]]
    return matches, misses, extras


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path, default=Path("local_video/video_dota2.mp4"))
    parser.add_argument("--t-end", type=float, default=31.0)
    parser.add_argument("--dt", type=float, default=0.25)
    parser.add_argument("--tol-sec", type=float, default=1.0)
    parser.add_argument(
        "--expected-times",
        default="",
        help="comma-separated expected event times in seconds",
    )
    parser.add_argument("--expected-side", default="right", choices=["left", "right", "unknown"])
    parser.add_argument("--learning-readme", type=Path, default=Path("learning/README.md"))
    args = parser.parse_args()

    if not args.video.is_file():
        raise SystemExit(f"Missing video: {args.video}")

    # Reuse detector from existing eval module.
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from for_tests.video_dota2_score_eval.analyze_video_dota2_score_changes import run_detector

    expected_events: list[Event]
    splice_windows: list[tuple[float, float]] = []
    if args.expected_times.strip():
        expected_events = [Event(t_sec=t, side=str(args.expected_side)) for t in parse_times(args.expected_times)]
    else:
        if not args.learning_readme.is_file():
            raise SystemExit(f"Missing learning readme: {args.learning_readme}")
        txt = args.learning_readme.read_text(encoding="utf-8")
        expected_events = parse_learning_events(txt)
        splice_windows = parse_splice_windows(txt)
    detected_raw, trace_rows = run_detector(args.video, dt=float(args.dt), t_end=float(args.t_end), t_start=0.0)
    detected = [
        Event(t_sec=float(ev.t_sec), side=str(ev.side))
        for ev in detected_raw
        if float(ev.t_sec) <= float(args.t_end) and not in_splice(float(ev.t_sec), splice_windows)
    ]
    expected_events = [ev for ev in expected_events if ev.t_sec <= float(args.t_end) and not in_splice(ev.t_sec, splice_windows)]

    matches, misses, extras = match_expected(expected_events, detected, tol_sec=float(args.tol_sec))

    # FP means detections outside all expected windows.
    exp_times = [ev.t_sec for ev in expected_events]
    fp_events = [ev for ev in extras if not in_any_window(ev.t_sec, exp_times, float(args.tol_sec))]
    dup_inside_windows = [ev for ev in extras if in_any_window(ev.t_sec, exp_times, float(args.tol_sec))]

    tp = len(matches)
    fn = len(misses)
    fp = len(fp_events)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    logs_dir = Path("for_tests/video_dota2_score_eval/logs")
    logs_dir.mkdir(parents=True, exist_ok=True)
    out = logs_dir / f"segment_eval_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    payload = {
        "video": str(args.video),
        "t_end": float(args.t_end),
        "dt": float(args.dt),
        "tol_sec": float(args.tol_sec),
        "expected_events": [{"t_sec": round(ev.t_sec, 3), "side": ev.side} for ev in expected_events],
        "splice_windows_sec": [[a, b] for a, b in splice_windows],
        "detected_events": [{"t_sec": round(ev.t_sec, 3), "side": ev.side} for ev in detected],
        "matches": matches,
        "misses": [{"t_sec": round(ev.t_sec, 3), "side": ev.side} for ev in misses],
        "false_positives": [{"t_sec": round(ev.t_sec, 3), "side": ev.side} for ev in fp_events],
        "duplicates_inside_expected_windows": [
            {"t_sec": round(ev.t_sec, 3), "side": ev.side} for ev in dup_inside_windows
        ],
        "metrics": {
            "tp": tp,
            "fn": fn,
            "fp": fp,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        },
        "trace_rows": trace_rows,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"segment 0..{float(args.t_end):.1f}s | tp={tp} fn={fn} fp={fp} "
        f"precision={precision:.3f} recall={recall:.3f} f1={f1:.3f}"
    )
    print("expected_count:", len(expected_events), "splice_windows:", splice_windows)
    print("misses:", [{"t": round(ev.t_sec, 3), "side": ev.side} for ev in misses])
    print("fp_times:", [round(ev.t_sec, 3) for ev in fp_events])
    print("dup_in_windows:", [round(ev.t_sec, 3) for ev in dup_inside_windows])
    print("log:", out)


if __name__ == "__main__":
    main()
