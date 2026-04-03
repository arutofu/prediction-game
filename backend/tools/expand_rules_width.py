from pathlib import Path

p = Path(r"e:/Work/Test/ai-game/frontend/src/app/page.tsx")
t = p.read_text(encoding="utf-8", errors="replace")

old = '            <div className="mb-3 grid grid-cols-1 lg:grid-cols-[minmax(0,0.62fr)_minmax(0,0.38fr)] gap-3 items-start">'
new = '            <div className="mb-3 w-full">'
if old not in t:
    raise SystemExit("target class not found")
t = t.replace(old, new, 1)

p.write_text(t, encoding="utf-8")
print("ok")
