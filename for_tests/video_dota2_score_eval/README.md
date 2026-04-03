# video_dota2 score change eval

Purpose: reproducible offline test for score-change detection on `local_video/video_dota2.mp4`.

Method:
- Expected checkpoints are parsed from `learning/README.md` section `## Dota2 ../local_video/video_dota2.mp4.`
- Expected score events are built as **digit changes between neighboring checkpoints**:
  - if left score changes -> expected `left` event at current checkpoint video time;
  - if right score changes -> expected `right` event at current checkpoint video time.
- Detector runs current backend score-only pipeline and keeps only events with description `score_hash_only`.
- Matching uses side-aware nearest event within tolerance window (`±1 sec` by default).
- Script reports two views:
  - `metrics` - strict pipeline emit-vs-expected comparison in continuous run;
  - `checkpoint_delta_eval.metrics` - change-vs-change comparison on labeled checkpoints.

Run:

```bash
py for_tests/video_dota2_score_eval/analyze_video_dota2_score_changes.py --video local_video/video_dota2.mp4 --tol-sec 1.0
```

Artifacts:
- JSON logs in `for_tests/video_dota2_score_eval/logs/`
- Includes expected events, detected events, matched/missed/extra, and metrics (`precision`, `recall`, `f1`).
