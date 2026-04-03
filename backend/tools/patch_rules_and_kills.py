from pathlib import Path
import re

p = Path(r"e:/Work/Test/ai-game/frontend/src/app/page.tsx")
t = p.read_text(encoding="utf-8")

# 1) Keep kills counter synced from HUD score when available.
needle = """            const gc = typeof p.game_clock_sec === \"number\" ? p.game_clock_sec : null;
            setDota2HudBar({"""
repl = """            const gc = typeof p.game_clock_sec === \"number\" ? p.game_clock_sec : null;
            if (sr != null && sd != null && sr >= 0 && sd >= 0) {
              setDotaKillCounter(sr + sd);
            }
            setDota2HudBar({"""
if needle not in t:
    raise SystemExit("needle for hud kill sync not found")
t = t.replace(needle, repl, 1)

# 2) Replace old one-paragraph rules intro with structured block.
start = t.find('          <div className="mb-4">\n            <h2 className="text-lg font-medium mb-2">')
if start == -1:
    raise SystemExit("rules block start not found")
mid = t.find('            <div className="space-y-2">', start)
if mid == -1:
    raise SystemExit("rules block body start not found")

new_intro = '''          <div className="mb-4">
            <h2 className="text-lg font-medium mb-2">Правила</h2>
            <div className="mb-3 max-w-3xl rounded border border-slate-700 bg-slate-900/50 p-3 text-xs text-slate-300 space-y-2">
              <p className="text-slate-200 font-medium">Как работает окно ответа (30 секунд)</p>
              <ul className="space-y-1 list-disc pl-5">
                <li>Окно всегда длиной 30 с и привязано к шагу 30 с на шкале.</li>
                <li>
                  Зона <span className="text-sky-300">0-9 c</span>: до 5 очков (если не сработала зона 10-20 с).
                </li>
                <li>
                  Зона <span className="text-emerald-300">10-20 c</span>: сразу 15 очков.
                </li>
                <li>
                  Зона <span className="text-amber-300">21-30 c</span>: 5 очков.
                </li>
                <li>После окончания окна: 0 очков.</li>
              </ul>
              <div className="pt-1">
                <p className="mb-1 text-slate-200 font-medium">Маркеры на таймлайне</p>
                <ul className="space-y-1">
                  <li className="flex items-center gap-2">
                    <span className="text-emerald-300">Зелёный — попадание</span>
                    <span className="inline-block h-4 w-0.5 bg-emerald-400" aria-hidden />
                  </li>
                  <li className="flex items-center gap-2">
                    <span className="text-amber-300">Оранжевый — промах</span>
                    <span className="inline-block h-4 w-0.5 bg-amber-400" aria-hidden />
                  </li>
                  <li className="flex items-center gap-2">
                    <span className="text-slate-300">Серый — ожидание</span>
                    <span className="inline-block h-4 w-0.5 bg-slate-500" aria-hidden />
                  </li>
                </ul>
              </div>
            </div>
'''

t = t[:start] + new_intro + t[mid:]
p.write_text(t, encoding="utf-8")
print("ok")
