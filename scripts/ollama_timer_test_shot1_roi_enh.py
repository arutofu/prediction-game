import os
import sys
from pathlib import Path


def main() -> None:
    repo = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo / "backend"))
    import app.services as s  # type: ignore

    roi_path = repo / "learning" / "tmp_debug" / "shot1_timer_roi_enh.png"
    b = roi_path.read_bytes()

    os.environ["OLLAMA_TIMEOUT_SEC"] = os.getenv("OLLAMA_TIMEOUT_SEC", "8")
    model = os.getenv("OLLAMA_VISION_MODEL", "llava")

    prompt = (
        "Read ONLY the Dota2 match timer MM:SS from this image. "
        "Return JSON exactly: {\"game_clock_sec\": <seconds>}. "
        "If unreadable, use -1."
    )

    parsed, err = s.call_ollama_vision_json(prompt, b, model, use_format_json=True)
    print("err:", err)
    print("parsed:", parsed)


if __name__ == "__main__":
    main()

