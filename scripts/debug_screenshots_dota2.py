import os
import re
import sys
from pathlib import Path


def parse_expected(readme_text: str) -> dict[int, dict]:
    # Parse blocks like:
    # - screenshot 1{ expected time: 3:44; expected deathsCount: 1:0; expected deadPlayersRightNow: 0; }
    expected: dict[int, dict] = {}
    pat = re.compile(r"- screenshot (\d+)\{(?P<body>.*?)\n\}", re.S)
    for m in pat.finditer(readme_text):
        n = int(m.group(1))
        body = m.group("body")

        tm = re.search(r"expected time:\s*([0-9]{1,2}):([0-9]{2})", body)
        dc = re.search(r"expected deathsCount:\s*([0-9]+):([0-9]+)", body)

        if tm:
            mm = int(tm.group(1))
            ss = int(tm.group(2))
            time_sec = mm * 60 + ss
        else:
            time_sec = None

        if dc:
            rad = int(dc.group(1))
            dire = int(dc.group(2))
        else:
            rad = dire = None

        expected[n] = {"time_sec": time_sec, "rad": rad, "dire": dire}

    return expected


def main() -> None:
    repo = Path(__file__).resolve().parent.parent
    learning = repo / "learning"
    shots_dir = learning / "screenshots"
    readme_path = learning / "README.md"

    readme_text = readme_path.read_text(encoding="utf-8")
    expected = parse_expected(readme_text)

    # Import backend OCR functions.
    sys.path.insert(0, str(repo / "backend"))
    import app.services as services  # type: ignore

    # Ensure classifier path doesn't interfere with OCR-only comparisons.
    os.environ.pop("AI_GAME_DOTA2_TIMER_CLASSIFIER", None)

    results = []
    for n in range(1, 11):
        img_path = shots_dir / f"{n}.png"
        if not img_path.exists():
            print(f"[missing] {img_path}")
            continue

        frame_bytes = img_path.read_bytes()
        timer_sec = services._dota2_timer_from_center_rapidocr(frame_bytes)
        state = services._dota2_state_from_rapidocr(frame_bytes)

        rad = state.get("score_radiant")
        dire = state.get("score_dire")
        results.append((n, timer_sec, rad, dire))

        exp = expected.get(n, {})
        print(
            f"shot {n}: extracted timer_sec={timer_sec} rad={rad} dire={dire} "
            f"| expected time_sec={exp.get('time_sec')} deathsCount={exp.get('rad')}:{exp.get('dire')}"
        )

    # Simple summary
    total = 0
    ok_timer_5s = 0
    for n, timer_sec, _rad, _dire in results:
        exp = expected.get(n)
        if not exp or exp.get("time_sec") is None or timer_sec is None:
            continue
        total += 1
        if abs(int(timer_sec) - int(exp["time_sec"])) <= 5:
            ok_timer_5s += 1

    if total:
        print(f"Timer within 5s: {ok_timer_5s}/{total}")
    else:
        print("Timer summary: no comparable samples (OCR returned None?)")


if __name__ == "__main__":
    main()

