from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.cv_hud_reader import Dota2HudReader


@dataclass
class Shot:
    idx: int
    path: Path
    exp_r: int
    exp_d: int
    exp_t: int


def load_shots(root: Path) -> list[Shot]:
    r = Dota2HudReader()
    times, scores = r._parse_learning_readme(root / "README.md")  # noqa: SLF001
    out: list[Shot] = []
    for idx, t in sorted(times.items()):
        p = root / "screenshots" / "dota2" / f"{idx}.png"
        if not p.is_file():
            continue
        s = scores.get(idx)
        if not s:
            continue
        out.append(Shot(idx=idx, path=p, exp_r=s[0], exp_d=s[1], exp_t=t))
    return out


def frange(center: float, delta: float, step: float) -> Iterable[float]:
    n = int(round((2 * delta) / step))
    for i in range(n + 1):
        yield round(center - delta + step * i, 6)


def tune_score_rois(shots: list[Shot]) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    best_left = None
    best_left_score = -1
    best_right = None
    best_right_score = -1

    r = Dota2HudReader()
    r.reset_templates()
    r.preload_templates_from_learning(Path("learning"))

    # narrow search around current defaults
    for lx in frange(0.458, 0.02, 0.004):
        for ly in frange(0.002, 0.01, 0.002):
            for lw in frange(0.030, 0.02, 0.004):
                lh = 0.052
                roi = (lx, ly, lw, lh)
                hits = 0
                for s in shots:
                    frame = r.decode_frame(s.path.read_bytes())
                    if frame is None:
                        continue
                    patches = r._extract_digits_generic(frame, [roi], expected_counts=(1, 2))  # noqa: SLF001
                    got = r._classify_score(patches) if patches else None  # noqa: SLF001
                    if got == s.exp_r:
                        hits += 1
                if hits > best_left_score:
                    best_left_score = hits
                    best_left = roi

    for rx in frange(0.512, 0.02, 0.004):
        for ry in frange(0.002, 0.01, 0.002):
            for rw in frange(0.030, 0.02, 0.004):
                rh = 0.052
                roi = (rx, ry, rw, rh)
                hits = 0
                for s in shots:
                    frame = r.decode_frame(s.path.read_bytes())
                    if frame is None:
                        continue
                    patches = r._extract_digits_generic(frame, [roi], expected_counts=(1, 2))  # noqa: SLF001
                    got = r._classify_score(patches) if patches else None  # noqa: SLF001
                    if got == s.exp_d:
                        hits += 1
                if hits > best_right_score:
                    best_right_score = hits
                    best_right = roi

    print("best_left", best_left, best_left_score, "/", len(shots))
    print("best_right", best_right, best_right_score, "/", len(shots))
    return best_left, best_right


if __name__ == "__main__":
    root = Path("learning")
    shots = load_shots(root)
    print(f"shots={len(shots)}")
    tune_score_rois(shots)
