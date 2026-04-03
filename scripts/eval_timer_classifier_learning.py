import re
import sys
from pathlib import Path


def parse_expected(readme_text: str) -> dict[int, int]:
    expected_time: dict[int, int] = {}
    pat = re.compile(r"- screenshot (\d+)\{(?P<body>.*?)\n\}", re.S)
    for m in pat.finditer(readme_text):
        n = int(m.group(1))
        body = m.group("body")
        tm = re.search(r"expected time:\s*([0-9]{1,2}):([0-9]{2})", body)
        if not tm:
            continue
        mm = int(tm.group(1))
        ss = int(tm.group(2))
        expected_time[n] = mm * 60 + ss
    return expected_time


def main() -> None:
    repo = Path(__file__).resolve().parent.parent
    learning = repo / "learning"
    shots_dir = learning / "screenshots"
    readme_text = (learning / "README.md").read_text(encoding="utf-8")
    expected = parse_expected(readme_text)

    sys.path.insert(0, str(repo / "backend"))
    import app.services as s  # type: ignore

    # Reset templates for a clean run.
    s._timer_digit_templates = {}  # type: ignore[attr-defined]
    s._timer_templates_ready = False  # type: ignore[attr-defined]
    # Some versions store these as globals, so ensure they're present.
    s._timer_template_collection_started = True if hasattr(s, "_timer_template_collection_started") else None  # type: ignore[attr-defined]

    extracted_count = 0
    for n in range(1, 11):
        img_path = shots_dir / f"{n}.png"
        if not img_path.exists():
            print("[missing]", img_path)
            continue
        fb = img_path.read_bytes()
        got = s._timer_extract_digit_images(fb)
        if got is None:
            print(f"shot {n}: digit extraction FAILED")
            continue
        digit_imgs, left_digit_count = got
        extracted_count += 1
        t_exp = expected.get(n)
        if t_exp is None:
            print(f"shot {n}: no expected time in README")
            continue
        s._timer_bootstrap_digit_templates(digit_imgs, left_digit_count, int(t_exp))

    ready = getattr(s, "_timer_templates_ready", False)
    # Print per-digit template counts.
    templ_counts = {}
    for d in range(10):
        lst = s._timer_digit_templates.get(d) if hasattr(s, "_timer_digit_templates") else None  # type: ignore[attr-defined]
        templ_counts[d] = len(lst) if isinstance(lst, list) else 0
    print("digit extraction OK for", extracted_count, "shots; templates_ready=", ready)
    print("template counts per digit:", templ_counts)

    # For evaluation: allow classification even if training readiness gate is strict.
    s._timer_templates_ready = True  # type: ignore[attr-defined]

    # Evaluate classification quality.
    correct_5s = 0
    total = 0
    for n in range(1, 11):
        img_path = shots_dir / f"{n}.png"
        if not img_path.exists():
            continue
        fb = img_path.read_bytes()
        got = s._timer_extract_digit_images(fb)
        if got is None:
            continue
        digit_imgs, _left_digit_count = got
        t_pred = s._timer_classify_from_templates(digit_imgs)
        t_exp = expected.get(n)
        if t_exp is None or t_pred is None:
            continue
        total += 1
        ok = abs(int(t_pred) - int(t_exp)) <= 5
        if ok:
            correct_5s += 1
        print(f"shot {n}: pred={t_pred} exp={t_exp} err={int(t_pred)-int(t_exp)} ok5s={ok}")

    if total:
        print(f"Timer accuracy within 5s: {correct_5s}/{total}")
    else:
        print("Timer accuracy: no comparable samples")


if __name__ == "__main__":
    main()

