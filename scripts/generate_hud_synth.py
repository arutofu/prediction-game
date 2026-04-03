from pathlib import Path
import json
import re

import cv2
import numpy as np


def clean_background(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mask = g > 65
    bg = img.copy()
    dark = img[g < 50]
    fill = np.array([20, 20, 20], dtype=np.uint8) if dark.size == 0 else np.median(dark, axis=0).astype(np.uint8)
    bg[mask] = fill
    return bg


def paste_text(bg, text, glyphs, spacing=1):
    out = bg.copy()
    items = [glyphs[ch] for ch in text if ch in glyphs]
    total_w = sum(p.shape[1] for p, _ in items) + spacing * (max(0, len(items) - 1))
    max_h = max((p.shape[0] for p, _ in items), default=0)
    h, w = out.shape[:2]
    x = max(0, (w - total_w) // 2)
    y = max(0, (h - max_h) // 2)
    for p, m in items:
        ph, pw = p.shape[:2]
        if x + pw > w or y + ph > h:
            break
        roi = out[y : y + ph, x : x + pw]
        mask = (m > 0)[:, :, None]
        roi[:] = np.where(mask, p, roi)
        x += pw + spacing
    return out


def parse_readme(readme_path: Path):
    text = readme_path.read_text(encoding="utf-8")
    pat = re.compile(r"- screenshot (\d+)\{(?P<body>.*?)\n\}", re.S)
    out = {}
    for m in pat.finditer(text):
        idx = int(m.group(1))
        body = m.group("body")
        tm = re.search(r"expected time:\s*([0-9]{1,2}):([0-9]{2})", body)
        sm = re.search(r"expected deathsCount:\s*(\d{1,3})\s*:\s*(\d{1,3})", body)
        if tm and sm:
            out[idx] = {"time": f"{int(tm.group(1)):d}:{int(tm.group(2)):02d}", "left": sm.group(1), "right": sm.group(2)}
    return out


def zone_crop(frame, zone, ref_w=1920, ref_h=1080):
    h, w = frame.shape[:2]
    x = int(zone["x"] * w / ref_w)
    y = int(zone["y"] * h / ref_h)
    ww = int(zone["w"] * w / ref_w)
    hh = int(zone["h"] * h / ref_h)
    x = max(0, min(x, w - 1))
    y = max(0, min(y, h - 1))
    ww = max(1, min(ww, w - x))
    hh = max(1, min(hh, h - y))
    return frame[y : y + hh, x : x + ww]


def extract_components(roi, min_h_ratio=0.30):
    g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    b = cv2.inRange(g, 135, 255)
    b = cv2.medianBlur(b, 3)
    n, _, st, _ = cv2.connectedComponentsWithStats(b, 8)
    rh, rw = g.shape[:2]
    boxes = []
    for i in range(1, n):
        x, y, w, h, a = [int(v) for v in st[i]]
        if a < 8:
            continue
        if h < int(rh * min_h_ratio):
            continue
        if w < 2 or w > int(rw * 0.8):
            continue
        boxes.append((x, y, w, h, a))
    boxes.sort(key=lambda t: t[0])
    patches = []
    for x, y, w, h, _ in boxes:
        p = roi[max(0, y - 1) : min(rh, y + h + 1), max(0, x - 1) : min(rw, x + w + 1)].copy()
        pg = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
        m = (pg > 120).astype(np.uint8) * 255
        patches.append((p, m))
    return patches


def pick_best(cands):
    # Choose candidate with largest bright mask area.
    scored = []
    for p, m in cands:
        scored.append((int((m > 0).sum()), p, m))
    scored.sort(key=lambda t: t[0], reverse=True)
    _, p, m = scored[0]
    return p, m


def main():
    root = Path("e:/Work/Test/ai-game")
    readme = root / "learning/README.md"
    mapping = json.loads((root / "backend/app/hud_mappings/dota2_hud.json").read_text(encoding="utf-8"))
    zones = mapping["zones"]
    labels = parse_readme(readme)

    out_score = root / "learning/screenshots/dota2/score"
    out_time = root / "learning/screenshots/dota2/time"
    out_score.mkdir(parents=True, exist_ok=True)
    out_time.mkdir(parents=True, exist_ok=True)
    for p in out_score.glob("*.png"):
        p.unlink(missing_ok=True)
    for p in out_time.glob("*.png"):
        p.unlink(missing_ok=True)

    # Background and ':' from user-provided reference chips.
    img_score_path = Path(
        "C:/Users/F_art/.cursor/projects/e-Work-Test-ai-game/assets/"
        "c__Users_F_art_AppData_Roaming_Cursor_User_workspaceStorage_"
        "26dc9f7b7799bb6651b7feab30f9a594_images_image-a8dde63f-67d6-4802-9a97-5e63a92e9c8b.png"
    )
    img_time_path = Path(
        "C:/Users/F_art/.cursor/projects/e-Work-Test-ai-game/assets/"
        "c__Users_F_art_AppData_Roaming_Cursor_User_workspaceStorage_"
        "26dc9f7b7799bb6651b7feab30f9a594_images_image-09c8374f-8e20-44e9-8db0-40c0a6b56944.png"
    )
    img_s = cv2.imread(str(img_score_path), cv2.IMREAD_COLOR)
    img_t = cv2.imread(str(img_time_path), cv2.IMREAD_COLOR)
    if img_s is None or img_t is None:
        raise RuntimeError("Reference chips not found")
    bg_s = clean_background(img_s)
    bg_t = clean_background(img_t)
    colon_patch = img_t[3:11, 20:25].copy()
    colon_mask = ((cv2.cvtColor(colon_patch, cv2.COLOR_BGR2GRAY) > 120).astype(np.uint8) * 255)

    score_bank = {str(i): [] for i in range(10)}
    time_bank = {str(i): [] for i in range(10)}

    for idx, meta in labels.items():
        p = root / "learning/screenshots/dota2" / f"{idx}.png"
        if not p.is_file():
            continue
        frame = cv2.imread(str(p), cv2.IMREAD_COLOR)
        if frame is None:
            continue
        left_roi = zone_crop(frame, zones["score_left"])
        right_roi = zone_crop(frame, zones["score_right"])
        timer_roi = zone_crop(frame, zones["timer"])

        for val, roi in ((meta["left"], left_roi), (meta["right"], right_roi)):
            comps = extract_components(roi, min_h_ratio=0.35)
            if not comps:
                continue
            if len(comps) > len(val):
                comps = sorted(comps, key=lambda it: int((it[1] > 0).sum()), reverse=True)[: len(val)]
                comps.sort(key=lambda it: it[0].shape[1])
            if len(comps) != len(val):
                continue
            for ch, patch in zip(val, comps):
                if ch in score_bank:
                    score_bank[ch].append(patch)

        t_digits = meta["time"].replace(":", "")
        t_comps = extract_components(timer_roi, min_h_ratio=0.28)
        if len(t_comps) > len(t_digits):
            t_comps = sorted(t_comps, key=lambda it: int((it[1] > 0).sum()), reverse=True)[: len(t_digits)]
            t_comps.sort(key=lambda it: it[0].shape[1])
        if len(t_comps) == len(t_digits):
            for ch, patch in zip(t_digits, t_comps):
                if ch in time_bank:
                    time_bank[ch].append(patch)

    score_glyph = {}
    time_glyph = {":": (colon_patch, colon_mask)}
    for d in "0123456789":
        if score_bank[d]:
            score_glyph[d] = pick_best(score_bank[d])
        if time_bank[d]:
            time_glyph[d] = pick_best(time_bank[d])

    # Fallback: use resized score glyph if some timer digit absent.
    for d in "0123456789":
        if d not in score_glyph:
            raise RuntimeError(f"Missing real score glyph for digit {d}")
        if d not in time_glyph:
            p, m = score_glyph[d]
            time_glyph[d] = (
                cv2.resize(p, (7, 10), interpolation=cv2.INTER_AREA),
                cv2.resize(m, (7, 10), interpolation=cv2.INTER_NEAREST),
            )

    for n in range(0, 21):
        txt = str(n)
        cv2.imwrite(str(out_score / f"{n:02d}.png"), paste_text(bg_s, txt, score_glyph, spacing=1))

    for sec in range(0, 72):
        mm, ss = sec // 60, sec % 60
        txt = f"{mm:02d}:{ss:02d}"
        cv2.imwrite(str(out_time / f"{sec:03d}_{txt.replace(':', '-')}.png"), paste_text(bg_t, txt, time_glyph, spacing=0))

    print("Generated score:", len(list(out_score.glob("*.png"))))
    print("Generated time:", len(list(out_time.glob("*.png"))))
    print("Real score glyphs:", sorted(score_glyph.keys()))
    print("Real time glyphs:", sorted(time_glyph.keys()))


if __name__ == "__main__":
    main()
