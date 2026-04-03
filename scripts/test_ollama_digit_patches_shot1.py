import os
import sys
from pathlib import Path


def main() -> None:
    repo = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo / "backend"))
    import app.services as s  # type: ignore

    b = (repo / "learning" / "screenshots" / "1.png").read_bytes()
    model = os.getenv("OLLAMA_VISION_MODEL", "llava")
    os.environ["OLLAMA_TIMEOUT_SEC"] = os.getenv("OLLAMA_TIMEOUT_SEC", "8")

    extracted = s._timer_extract_digit_images(b)
    print("extracted:", extracted is not None)
    if extracted is None:
        return
    digit_imgs, left_digit_count = extracted
    print("digit patches:", len(digit_imgs), "left_digit_count:", left_digit_count)

    digits = s._dota2_digits_from_ollama_digit_patches(digit_imgs, model)
    print("ollama digits:", digits)


if __name__ == "__main__":
    main()

