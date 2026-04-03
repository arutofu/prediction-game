# score_change_debug

Purpose: internal test bench for score-change detection quality on static sample frames treated as pseudo-video frames.

## Contents
- `input_samples/` - copied score crop samples from real stream
- `analyze_score_samples.py` - baseline pairwise metrics
- `analyze_score_samples_v2.py` - tri-state detector (`changed` / `no_change` / `no_data`) + temporal voting
- `logs/` - output logs from test runs

## Run
```bash
py for_tests/score_change_debug/analyze_score_samples.py
py for_tests/score_change_debug/analyze_score_samples_v2.py
```

## Notes
- This is internal tooling for debugging detector behavior and threshold tuning.
- v2 uses strict+fallback near-white masks, quality gating and 2/3 voting over valid transitions.

- uild_video_from_samples.py - builds generated/score_samples_seq.mp4 from input samples
- nalyze_score_video_v2.py - runs tri-state detection over frames from generated video

