"""
Offline eval: Dota2 kill events vs expected cumulative counts (video time in seconds).
"""
from __future__ import annotations

import argparse
import os
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.chdir(ROOT)

import cv2  # noqa: E402

warnings.filterwarnings(
    "ignore",
    message=r".*Core Pydantic V1 functionality isn't compatible with Python 3\.14.*",
    category=UserWarning,
)

EXPECTED_CHECKPOINTS: list[tuple[float, int]] = [
    (7.0, 0),
    (13.0, 1),
    (16.0, 3),
    (20.0, 5),
    (23.0, 7),
]


def run_eval(video: Path, t_end: float, dt: float) -> tuple[int, list[tuple[float, int, int]], list[str]]:
    from backend.app.event_pipeline import EventPipelineManager
    from backend.app.services import normalize_and_filter_changes

    mgr = EventPipelineManager()
    mgr._reset_kill_tracks()
    mgr._recent_event_keys.clear()

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"Cannot open video: {video}")

    prev_state: dict = {}
    cumulative = 0
    log: list[str] = []
    samples: list[tuple[float, int, int]] = []

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0) or 30.0
    t = 0.0
    tick = 0
    last_cp_idx = 0
    target_idxs: list[int] = []
    target_times: list[float] = []
    tt = 0.0
    while tt <= t_end + 1e-6:
        target_idxs.append(max(0, int(round(tt * fps))))
        target_times.append(tt)
        tt += dt
    cur_target = 0
    frame_idx = -1
    last_bottom_insert_t = -999.0

    while t <= t_end + 1e-6:
        wanted_idx = target_idxs[cur_target]
        frame = None
        while frame_idx < wanted_idx:
            ok, bgr = cap.read()
            frame_idx += 1
            if not ok:
                break
            frame = bgr
        if frame is None:
            log.append(f"t={t:.2f}s: no frame")
            break

        step = mgr._dota2_detect_kill_step(frame, tick, t)
        cur = dict(step["current_state"])
        cur["_playback_seek_sec"] = float(t)
        filtered = normalize_and_filter_changes(
            discipline="dota2",
            previous_state=prev_state,
            current_state=cur,
            changes=list(step["changes"]),
        )

        # Consolidate rapid duplicate bottom-insert detections.
        consolidated: list[dict] = []
        for d in filtered:
            desc = str(d.get("description") or "")
            if desc.startswith("killfeed_bottom_insert"):
                if (t - last_bottom_insert_t) < 1.10:
                    continue
                last_bottom_insert_t = t
            consolidated.append(d)

        deduped = mgr._dedup_kill_changes(consolidated)
        cumulative += len(deduped)
        if deduped:
            for d in deduped:
                log.append(
                    f"t={t:.2f}s tick={tick} +kill desc={d.get('description')} "
                    f"vz={d.get('video_time_sec')}"
                )

        while last_cp_idx < len(EXPECTED_CHECKPOINTS) and t + 1e-9 >= EXPECTED_CHECKPOINTS[last_cp_idx][0]:
            bound, exp = EXPECTED_CHECKPOINTS[last_cp_idx]
            samples.append((bound, exp, cumulative))
            last_cp_idx += 1

        if abs((t % 5.0)) < 1e-6:
            print(f"progress t={t:.1f}s cumulative={cumulative}", flush=True)

        prev_state = cur
        tick += 1
        cur_target += 1
        if cur_target >= len(target_times):
            break
        t = target_times[cur_target]

    cap.release()
    return cumulative, samples, log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", type=Path, default=ROOT / "local_video" / "video_dota2.mp4")
    ap.add_argument("--t-end", type=float, default=24.0)
    ap.add_argument("--dt", type=float, default=0.25)
    args = ap.parse_args()

    if not args.video.is_file():
        print(f"SKIP: video not found: {args.video}")
        raise SystemExit(0)

    final_cum, samples, log = run_eval(args.video, args.t_end, args.dt)
    print(f"video={args.video} dt={args.dt} t_end={args.t_end} final_cumulative={final_cum}")
    ok_all = True
    for bound, exp, act in samples:
        match = act == exp
        ok_all = ok_all and match
        print(f"  checkpoint t<={bound:.0f}s: expected_cumulative={exp} actual={act}  [{'OK' if match else 'FAIL'}]")
    print("--- event log (non-empty ticks) ---")
    for line in log[:80]:
        print(line)
    raise SystemExit(0 if ok_all else 2)


if __name__ == "__main__":
    main()
