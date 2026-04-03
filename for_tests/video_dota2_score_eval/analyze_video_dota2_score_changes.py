from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@dataclass(frozen=True)
class Checkpoint:
    video_sec: int
    game_clock_sec: int
    left: int
    right: int


@dataclass(frozen=True)
class ScoreEvent:
    t_sec: float
    side: str
    source: str
    desc: str = ""


@dataclass(frozen=True)
class CheckpointExtraction:
    video_sec: int
    expected_game_clock_sec: int
    expected_left: int
    expected_right: int
    extracted_game_clock_sec: int | None
    left_hash: int | None
    right_hash: int | None
    left_mask_hash: int | None
    right_mask_hash: int | None
    left_mask_ratio: float
    right_mask_ratio: float
    left_mask_count: int
    right_mask_count: int


def _parse_mmss(text: str) -> int:
    mm, ss = text.split(":")
    return int(mm) * 60 + int(ss)


def parse_learning_video_section(readme_text: str) -> list[Checkpoint]:
    header = "## Dota2 ../local_video/video_dota2.mp4."
    idx = readme_text.find(header)
    if idx < 0:
        return []
    tail = readme_text[idx:]
    # Stop at next markdown header if present.
    next_h = tail.find("\n## ", 1)
    section = tail if next_h < 0 else tail[:next_h]
    pat = re.compile(
        r"- videoTime\s+([0-9]{2}:[0-9]{2})\{\s*"
        r"expected time:\s*([0-9]{1,2}:[0-9]{2})\s*;\s*"
        r"expected deathsCount:\s*([0-9]+):([0-9]+)\s*;",
        re.S,
    )
    out: list[Checkpoint] = []
    for m in pat.finditer(section):
        out.append(
            Checkpoint(
                video_sec=_parse_mmss(m.group(1)),
                game_clock_sec=_parse_mmss(m.group(2)),
                left=int(m.group(3)),
                right=int(m.group(4)),
            )
        )
    return sorted(out, key=lambda x: x.video_sec)


def parse_learning_splice_windows(readme_text: str) -> list[tuple[float, float]]:
    header = "## Dota2 ../local_video/video_dota2.mp4."
    idx = readme_text.find(header)
    if idx < 0:
        return []
    line = ""
    for ln in readme_text[idx:].splitlines():
        if ln.startswith(header):
            line = ln
            break
    pairs = re.findall(r"([0-9]{2}:[0-9]{2})-([0-9]{2}:[0-9]{2})", line)
    out: list[tuple[float, float]] = []
    for a, b in pairs:
        am, ass = a.split(":")
        bm, bss = b.split(":")
        out.append((float(int(am) * 60 + int(ass)), float(int(bm) * 60 + int(bss))))
    return out


def _in_splice(t_sec: float, splice_windows: list[tuple[float, float]]) -> bool:
    return any(float(a) <= float(t_sec) <= float(b) for a, b in splice_windows)


def build_expected_score_events(checkpoints: list[Checkpoint]) -> list[ScoreEvent]:
    events: list[ScoreEvent] = []
    if not checkpoints:
        return events
    prev = checkpoints[0]
    for cur in checkpoints[1:]:
        # One expected event per timestamp when either score side changes.
        if cur.left != prev.left or cur.right != prev.right:
            events.append(ScoreEvent(t_sec=float(cur.video_sec), side="unknown", source="expected"))
        prev = cur
    return events


def run_detector(
    video: Path,
    dt: float,
    t_end: float | None,
    t_start: float = 0.0,
    splice_windows: list[tuple[float, float]] | None = None,
) -> tuple[list[ScoreEvent], list[dict[str, Any]]]:
    from backend.app.event_pipeline import EventPipelineManager
    from backend.app.services import normalize_and_filter_changes

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"Cannot open video: {video}")

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0) or 30.0
    duration = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0) / fps
    start_sec = max(0.0, float(t_start))
    end_sec = duration if t_end is None else min(duration, float(t_end))
    sample_times: list[float] = []
    t = start_sec
    while t <= end_sec + 1e-9:
        sample_times.append(t)
        t += float(dt)

    mgr = EventPipelineManager()
    mgr._reset_kill_tracks()
    mgr._recent_event_keys.clear()

    prev_state: dict[str, Any] = {}
    out: list[ScoreEvent] = []
    trace_rows: list[dict[str, Any]] = []
    frame_idx = -1
    tick = 0

    target_idxs = [max(0, int(round(tv * fps))) for tv in sample_times]
    cur_target = 0
    total_targets = len(target_idxs)
    while cur_target < len(target_idxs):
        wanted_idx = target_idxs[cur_target]
        frame = None
        while frame_idx < wanted_idx:
            ok, bgr = cap.read()
            frame_idx += 1
            if not ok:
                break
            frame = bgr
        if frame is None:
            break

        tv = sample_times[cur_target]
        step = mgr._dota2_detect_kill_step(frame, tick, tv)
        cur = dict(step["current_state"])
        cur["_playback_seek_sec"] = float(tv)
        filtered = normalize_and_filter_changes(
            discipline="dota2",
            previous_state=prev_state,
            current_state=cur,
            changes=list(step["changes"]),
        )
        deduped = mgr._dedup_kill_changes(filtered)
        dbg = dict(step.get("counter_dbg") or {})
        counter_changes_count = int(step.get("counter_changes_count", 0) or 0)
        emitted_sides: list[str] = []
        for ev in deduped:
            desc = str(ev.get("description") or "")
            if "score_hash_only" not in desc:
                continue
            side = str(ev.get("side") or "")
            if side not in ("left", "right"):
                continue
            emitted_sides.append(side)
            ev_t = ev.get("score_peak_seek_sec")
            if not isinstance(ev_t, (int, float)):
                ev_t = tv
            if splice_windows and _in_splice(float(ev_t), splice_windows):
                continue
            out.append(ScoreEvent(t_sec=float(ev_t), side=side, source="detected", desc=desc))
        trace_rows.append(
            {
                "t_sec": round(float(tv), 3),
                "counter_changes_count": counter_changes_count,
                "emitted_sides": emitted_sides,
                "dml": int(dbg.get("dml", 0) or 0),
                "dmr": int(dbg.get("dmr", 0) or 0),
                "dl": int(dbg.get("dl", 0) or 0),
                "dr": int(dbg.get("dr", 0) or 0),
                "dp_l": round(float(dbg.get("dp_l", 0.0) or 0.0), 3),
                "dp_r": round(float(dbg.get("dp_r", 0.0) or 0.0), 3),
                "lmr": round(float(dbg.get("lmr", 0.0) or 0.0), 5),
                "rmr": round(float(dbg.get("rmr", 0.0) or 0.0), 5),
                "lmc": int(dbg.get("lmc", 0) or 0),
                "rmc": int(dbg.get("rmc", 0) or 0),
                "left_voted": bool(dbg.get("score_left_voted")),
                "right_voted": bool(dbg.get("score_right_voted")),
                "left_raw": bool(dbg.get("score_left_raw")),
                "right_raw": bool(dbg.get("score_right_raw")),
                "paused_like": bool(dbg.get("paused_like")),
                "episode_hot": bool(dbg.get("score_episode_hot")),
                "vote_l": int(dbg.get("score_left_votes", 0) or 0),
                "vote_r": int(dbg.get("score_right_votes", 0) or 0),
            }
        )

        prev_state = cur
        tick += 1
        cur_target += 1
        if cur_target % 25 == 0 or cur_target == total_targets:
            print(f"progress: {cur_target}/{total_targets} sampled points", flush=True)

    cap.release()
    return out, trace_rows


def evaluate_expected_event_windows(
    detected_events: list[ScoreEvent],
    trace_rows: list[dict[str, Any]],
    expected_events: list[ScoreEvent],
    tol_sec: float,
    pre_sec: float,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    hit_count = 0
    miss_count = 0
    extra_in_window = 0
    for i, exp in enumerate(expected_events, start=1):
        ws = max(0.0, exp.t_sec - pre_sec)
        we = exp.t_sec + tol_sec
        local_same_side = [
            ev
            for ev in detected_events
            if (exp.side == "unknown" or ev.side == exp.side) and ws <= ev.t_sec <= we
        ]
        local_match = [ev for ev in local_same_side if abs(ev.t_sec - exp.t_sec) <= tol_sec]
        matched = len(local_match) > 0
        if matched:
            hit_count += 1
            nearest = sorted(local_match, key=lambda x: abs(x.t_sec - exp.t_sec))[0]
            nearest_t = nearest.t_sec
            abs_err = round(abs(nearest_t - exp.t_sec), 3)
        else:
            miss_count += 1
            nearest_t = None
            abs_err = None
        tr_local = [r for r in trace_rows if ws <= float(r.get("t_sec", -1.0)) <= we]
        voted_any = any(bool(r.get("left_voted")) or bool(r.get("right_voted")) for r in tr_local)
        raw_any = any(bool(r.get("left_raw")) or bool(r.get("right_raw")) for r in tr_local)
        low_data_all = bool(tr_local) and all(
            int(r.get("lmc", 0)) < 3 and int(r.get("rmc", 0)) < 3 for r in tr_local
        )
        paused_hot_blocks = sum(
            1 for r in tr_local if (bool(r.get("paused_like")) or bool(r.get("episode_hot")))
        )
        if matched:
            miss_reason = ""
        elif low_data_all:
            miss_reason = "no_data_low_mask"
        elif voted_any and not local_match:
            miss_reason = "timing_out_of_tolerance"
        elif raw_any and not voted_any:
            miss_reason = "raw_without_vote"
        elif paused_hot_blocks > 0 and (raw_any or voted_any):
            miss_reason = "blocked_by_pause_or_hot"
        else:
            miss_reason = "no_signal_in_window"
        # Additional same-side detections in the same window (potential duplicate/noise).
        extras = max(0, len(local_same_side) - (1 if matched else 0))
        extra_in_window += extras
        rows.append(
            {
                "idx": i,
                "expected_t_sec": exp.t_sec,
                "side": exp.side,
                "window_start_sec": ws,
                "window_end_sec": we,
                "matched": matched,
                "nearest_detected_t_sec": nearest_t,
                "abs_error_sec": abs_err,
                "local_side_events": [{"t_sec": ev.t_sec, "side": ev.side} for ev in local_same_side],
                "extra_same_side_events_in_window": extras,
                "trace_points_in_window": len(tr_local),
                "voted_any_in_window": voted_any,
                "raw_any_in_window": raw_any,
                "paused_or_hot_frames_in_window": paused_hot_blocks,
                "miss_reason": miss_reason,
            }
        )
        print(
            f"iter-window {i}/{len(expected_events)} t={exp.t_sec:.1f} side={exp.side} "
            f"matched={int(matched)} local_events={len(local_same_side)}",
            flush=True,
        )
    accuracy = hit_count / len(expected_events) if expected_events else 0.0
    return {
        "params": {"tol_sec": tol_sec, "pre_sec": pre_sec},
        "total_expected": len(expected_events),
        "hit_count": hit_count,
        "miss_count": miss_count,
        "accuracy": round(accuracy, 4),
        "extra_same_side_events_in_window": extra_in_window,
        "rows": rows,
    }


def match_events(
    expected: list[ScoreEvent],
    detected: list[ScoreEvent],
    tol_sec: float,
) -> tuple[list[dict[str, Any]], list[ScoreEvent], list[ScoreEvent]]:
    detected_used = [False] * len(detected)
    matches: list[dict[str, Any]] = []
    misses: list[ScoreEvent] = []

    for exp in expected:
        best_i = -1
        best_dt = 1e9
        for i, det in enumerate(detected):
            if detected_used[i]:
                continue
            if exp.side != "unknown" and det.side != exp.side:
                continue
            dt = abs(det.t_sec - exp.t_sec)
            if dt <= tol_sec and dt < best_dt:
                best_dt = dt
                best_i = i
        if best_i >= 0:
            detected_used[best_i] = True
            matches.append(
                {
                    "side": exp.side,
                    "expected_t": exp.t_sec,
                    "detected_t": detected[best_i].t_sec,
                    "abs_error_sec": round(best_dt, 3),
                }
            )
        else:
            misses.append(exp)

    extras = [det for i, det in enumerate(detected) if not detected_used[i]]
    return matches, misses, extras


def run_checkpoint_extraction(video: Path, checkpoints: list[Checkpoint]) -> list[CheckpointExtraction]:
    from backend.app import services as s
    from backend.app.cv_hud_reader import get_dota2_hud_reader

    out: list[CheckpointExtraction] = []
    reader = get_dota2_hud_reader()
    for cp in checkpoints:
        frame = s.extract_frame_from_local_file(str(video), int(cp.video_sec))
        if not frame:
            out.append(
                CheckpointExtraction(
                    video_sec=cp.video_sec,
                    expected_game_clock_sec=cp.game_clock_sec,
                    expected_left=cp.left,
                    expected_right=cp.right,
                    extracted_game_clock_sec=None,
                    left_hash=None,
                    right_hash=None,
                    left_mask_hash=None,
                    right_mask_hash=None,
                    left_mask_ratio=0.0,
                    right_mask_ratio=0.0,
                    left_mask_count=0,
                    right_mask_count=0,
                )
            )
            continue
        st = s._dota2_state_from_rapidocr(frame)
        img = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
        sig = reader.kill_counter_change_signal(img) if img is not None else {}
        gc = st.get("game_clock_sec")
        out.append(
            CheckpointExtraction(
                video_sec=cp.video_sec,
                expected_game_clock_sec=cp.game_clock_sec,
                expected_left=cp.left,
                expected_right=cp.right,
                extracted_game_clock_sec=int(gc) if isinstance(gc, int) and gc >= 0 else None,
                left_hash=int(sig.get("left_hash")) if sig and sig.get("left_hash") is not None else None,
                right_hash=int(sig.get("right_hash")) if sig and sig.get("right_hash") is not None else None,
                left_mask_hash=int(sig.get("left_mask_hash")) if sig and sig.get("left_mask_hash") is not None else None,
                right_mask_hash=int(sig.get("right_mask_hash")) if sig and sig.get("right_mask_hash") is not None else None,
                left_mask_ratio=float(sig.get("left_mask_ratio", 0.0) or 0.0),
                right_mask_ratio=float(sig.get("right_mask_ratio", 0.0) or 0.0),
                left_mask_count=int(sig.get("left_mask_count", 0) or 0),
                right_mask_count=int(sig.get("right_mask_count", 0) or 0),
            )
        )
    return out


def evaluate_checkpoint_delta_mode(
    checkpoints: list[Checkpoint],
    extracted: list[CheckpointExtraction],
    tol_sec: float,
) -> dict[str, Any]:
    # Timer quality at checkpoints.
    timer_total = len(extracted)
    timer_ok = 0
    for row in extracted:
        if row.extracted_game_clock_sec is None:
            continue
        if abs(row.extracted_game_clock_sec - row.expected_game_clock_sec) <= tol_sec:
            timer_ok += 1

    # Score-change quality between neighbor checkpoints.
    expected_events = build_expected_score_events(checkpoints)
    from backend.app.event_pipeline import EventPipelineManager

    mgr = EventPipelineManager()
    det_events: list[ScoreEvent] = []
    for i in range(1, len(extracted)):
        prev = extracted[i - 1]
        cur = extracted[i]
        left_valid = bool(cur.left_mask_count >= 3 and cur.left_mask_ratio >= 0.0040)
        right_valid = bool(cur.right_mask_count >= 3 and cur.right_mask_ratio >= 0.0040)
        dlh = (
            mgr._hamming64(prev.left_hash, cur.left_hash)
            if prev.left_hash is not None and cur.left_hash is not None
            else 0
        )
        drh = (
            mgr._hamming64(prev.right_hash, cur.right_hash)
            if prev.right_hash is not None and cur.right_hash is not None
            else 0
        )
        dml = (
            mgr._hamming64(prev.left_mask_hash, cur.left_mask_hash)
            if prev.left_mask_hash is not None and cur.left_mask_hash is not None
            else 0
        )
        dmr = (
            mgr._hamming64(prev.right_mask_hash, cur.right_mask_hash)
            if prev.right_mask_hash is not None and cur.right_mask_hash is not None
            else 0
        )
        left_changed = left_valid and ((dlh >= 6 and dml >= 2) or (dml >= 4 and dlh >= 4))
        right_changed = right_valid and ((drh >= 6 and dmr >= 2) or (dmr >= 4 and drh >= 4))
        if left_changed:
            det_events.append(ScoreEvent(t_sec=float(cur.video_sec), side="left", source="detected_checkpoint_delta"))
        if right_changed:
            det_events.append(ScoreEvent(t_sec=float(cur.video_sec), side="right", source="detected_checkpoint_delta"))

    matches, misses, extras = match_events(expected_events, det_events, tol_sec=tol_sec)
    tp = len(matches)
    fn = len(misses)
    fp = len(extras)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    return {
        "checkpoint_rows": [
            {
                "video_sec": r.video_sec,
                "expected_game_clock_sec": r.expected_game_clock_sec,
                "expected_left": r.expected_left,
                "expected_right": r.expected_right,
                "extracted_game_clock_sec": r.extracted_game_clock_sec,
                "left_hash": r.left_hash,
                "right_hash": r.right_hash,
                "left_mask_hash": r.left_mask_hash,
                "right_mask_hash": r.right_mask_hash,
                "left_mask_ratio": round(r.left_mask_ratio, 6),
                "right_mask_ratio": round(r.right_mask_ratio, 6),
                "left_mask_count": r.left_mask_count,
                "right_mask_count": r.right_mask_count,
            }
            for r in extracted
        ],
        "timer_metrics": {
            "total": timer_total,
            "ok_within_tol": timer_ok,
            "accuracy": round(timer_ok / timer_total, 4) if timer_total > 0 else 0.0,
            "tol_sec": tol_sec,
        },
        "expected_events": [{"t_sec": e.t_sec, "side": e.side} for e in expected_events],
        "detected_events": [{"t_sec": e.t_sec, "side": e.side} for e in det_events],
        "matches": matches,
        "misses": [{"t_sec": e.t_sec, "side": e.side} for e in misses],
        "extras": [{"t_sec": e.t_sec, "side": e.side} for e in extras],
        "metrics": {
            "tp": tp,
            "fn": fn,
            "fp": fp,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path, default=ROOT / "local_video" / "video_dota2.mp4")
    parser.add_argument("--learning-readme", type=Path, default=ROOT / "learning" / "README.md")
    parser.add_argument("--dt", type=float, default=0.25, help="detector sampling period, seconds")
    parser.add_argument("--tol-sec", type=float, default=1.0, help="matching tolerance, seconds")
    parser.add_argument("--t-end", type=float, default=None, help="optional max video seconds")
    parser.add_argument("--pre-sec", type=float, default=3.0, help="seconds before expected time for local-window eval")
    parser.add_argument("--pre-sec-list", type=str, default="", help="comma-separated list for iterative window eval (e.g. 2,3,5)")
    args = parser.parse_args()

    if not args.video.is_file():
        raise SystemExit(f"Missing video: {args.video}")
    if not args.learning_readme.is_file():
        raise SystemExit(f"Missing learning readme: {args.learning_readme}")

    checkpoints = parse_learning_video_section(args.learning_readme.read_text(encoding="utf-8"))
    if len(checkpoints) < 2:
        raise SystemExit("Could not parse enough video checkpoints from learning/README.md")
    splice_windows = parse_learning_splice_windows(args.learning_readme.read_text(encoding="utf-8"))
    expected = [e for e in build_expected_score_events(checkpoints) if not _in_splice(e.t_sec, splice_windows)]
    detected, trace_rows = run_detector(
        args.video,
        dt=float(args.dt),
        t_end=args.t_end,
        splice_windows=splice_windows,
    )
    matches, misses, extras = match_events(expected, detected, tol_sec=float(args.tol_sec))

    tp = len(matches)
    fn = len(misses)
    fp = len(extras)
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    now = datetime.now().strftime("%Y%m%d-%H%M%S")
    logs_dir = ROOT / "for_tests" / "video_dota2_score_eval" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    out_path = logs_dir / f"video_dota2_score_eval_{now}.json"
    extractions = run_checkpoint_extraction(args.video, checkpoints)
    checkpoint_delta_eval = evaluate_checkpoint_delta_mode(
        checkpoints=checkpoints,
        extracted=extractions,
        tol_sec=float(args.tol_sec),
    )
    expected_window_eval = evaluate_expected_event_windows(
        detected_events=detected,
        trace_rows=trace_rows,
        expected_events=expected,
        tol_sec=float(args.tol_sec),
        pre_sec=float(args.pre_sec),
    )
    expected_window_eval_iters: list[dict[str, Any]] = []
    if args.pre_sec_list.strip():
        vals = []
        for x in args.pre_sec_list.split(","):
            x = x.strip()
            if not x:
                continue
            vals.append(float(x))
        for pre in vals:
            expected_window_eval_iters.append(
                evaluate_expected_event_windows(
                    detected_events=detected,
                    trace_rows=trace_rows,
                    expected_events=expected,
                    tol_sec=float(args.tol_sec),
                    pre_sec=float(pre),
                )
            )

    report = {
        "video": str(args.video),
        "learning_readme": str(args.learning_readme),
        "dt": float(args.dt),
        "tol_sec": float(args.tol_sec),
        "t_end": args.t_end,
        "expected_events": [{"t_sec": e.t_sec, "side": e.side} for e in expected],
        "splice_windows_sec": [[a, b] for a, b in splice_windows],
        "detected_events": [{"t_sec": e.t_sec, "side": e.side} for e in detected],
        "trace_rows": trace_rows,
        "matches": matches,
        "misses": [{"t_sec": e.t_sec, "side": e.side} for e in misses],
        "extras": [{"t_sec": e.t_sec, "side": e.side} for e in extras],
        "metrics": {
            "tp": tp,
            "fn": fn,
            "fp": fp,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        },
        "checkpoint_delta_eval": checkpoint_delta_eval,
        "expected_window_eval": expected_window_eval,
        "expected_window_eval_iters": expected_window_eval_iters,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"checkpoints={len(checkpoints)} expected_events={len(expected)} detected_events={len(detected)}")
    print(
        "metrics:",
        f"tp={tp} fn={fn} fp={fp} precision={precision:.3f} recall={recall:.3f} f1={f1:.3f}",
    )
    cdm = checkpoint_delta_eval.get("metrics", {})
    tmr = checkpoint_delta_eval.get("timer_metrics", {})
    print(
        "checkpoint-delta metrics:",
        f"tp={cdm.get('tp')} fn={cdm.get('fn')} fp={cdm.get('fp')} "
        f"precision={float(cdm.get('precision', 0.0)):.3f} "
        f"recall={float(cdm.get('recall', 0.0)):.3f} "
        f"f1={float(cdm.get('f1', 0.0)):.3f}",
    )
    print(
        "timer metrics:",
        f"ok={tmr.get('ok_within_tol')}/{tmr.get('total')} "
        f"acc={float(tmr.get('accuracy', 0.0)):.3f} tol={tmr.get('tol_sec')}",
    )
    ew = expected_window_eval
    miss_reasons: dict[str, int] = {}
    for row in list(ew.get("rows") or []):
        if row.get("matched"):
            continue
        rr = str(row.get("miss_reason") or "unknown")
        miss_reasons[rr] = int(miss_reasons.get(rr, 0)) + 1
    print(
        "expected-window metrics:",
        f"hits={ew.get('hit_count')}/{ew.get('total_expected')} "
        f"acc={float(ew.get('accuracy', 0.0)):.3f} "
        f"miss={ew.get('miss_count')} extra={ew.get('extra_same_side_events_in_window')}",
    )
    if miss_reasons:
        print("expected-window miss reasons:", miss_reasons)
    if expected_window_eval_iters:
        print("expected-window iterative:")
        for row in expected_window_eval_iters:
            p = row.get("params", {})
            print(
                f"  pre={p.get('pre_sec')} "
                f"hits={row.get('hit_count')}/{row.get('total_expected')} "
                f"acc={float(row.get('accuracy', 0.0)):.3f} "
                f"extra={row.get('extra_same_side_events_in_window')}"
            )
    print(f"log: {out_path}")


if __name__ == "__main__":
    main()
