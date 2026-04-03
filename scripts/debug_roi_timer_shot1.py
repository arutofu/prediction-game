from pathlib import Path


def main() -> None:
    import cv2
    import numpy as np

    repo = Path(__file__).resolve().parent.parent
    img_path = repo / "learning" / "screenshots" / "1.png"
    out_dir = repo / "learning" / "tmp_debug"
    out_dir.mkdir(parents=True, exist_ok=True)

    b = img_path.read_bytes()
    img = cv2.imdecode(np.frombuffer(b, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit("Failed to decode PNG")

    h0, w0 = img.shape[:2]
    x0 = int(w0 * 0.20)
    y0 = int(h0 * 0.00)
    ww = int(w0 * 0.60)
    hh = int(h0 * 0.28)
    x0 = max(0, min(x0, w0 - 1))
    y0 = max(0, min(y0, h0 - 1))
    ww = max(1, min(ww, w0 - x0))
    hh = max(1, min(hh, h0 - y0))

    roi = img[y0 : y0 + hh, x0 : x0 + ww]

    target_w = 3200
    scale = target_w / max(1, roi.shape[1])
    roi_r = cv2.resize(roi, (target_w, int(roi.shape[0] * scale)), interpolation=cv2.INTER_LANCZOS4)

    raw_path = out_dir / "shot1_timer_roi_raw.png"
    cv2.imwrite(str(raw_path), roi_r)

    gray = cv2.cvtColor(roi_r, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray = clahe.apply(gray)
    blur = cv2.GaussianBlur(gray, (0, 0), 1.2)
    sharp = cv2.addWeighted(gray, 1.6, blur, -0.6, 0)
    roi_bgr = cv2.cvtColor(sharp, cv2.COLOR_GRAY2BGR)

    enh_path = out_dir / "shot1_timer_roi_enh.png"
    cv2.imwrite(str(enh_path), roi_bgr)

    print("saved:", raw_path, enh_path)
    print("orig_size:", w0, h0, "roi_size:", ww, hh, "roi_resized_size:", roi_r.shape[1], roi_r.shape[0])


if __name__ == "__main__":
    main()

