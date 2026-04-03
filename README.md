# Prediction Game - AI-Orchestrated Live Stream Competition

A full-stack prototype where viewers compete in a **shared lobby**: they place time-aligned predictions on a synchronized video stream while the backend **ingests the same timeline**, runs a **computer-vision / HUD pipeline**, resolves events, scores answers, and pushes **real-time updates** over WebSockets.

The frontend is the **orchestration surface**-it does not run model inference; it syncs playback, surfaces pipeline telemetry, and keeps multiplayer state consistent.

---

## Highlights

| Area | What it demonstrates |
|------|----------------------|
| **Real-time** | JWT auth, WebSocket broadcasts, lobby lifecycle (ready state, countdown, reset when empty). |
| **Playback sync** | Server-authoritative-ish sync with client ticks; **VOD** vs **`live_locked`** (no scrub; aligned “live” behaviour). |
| **Embeds** | YouTube (IFrame API), Rutube (`postMessage`), local HTML5 video for reproducible tests. |
| **Game design** | 30-second answer windows, tiered scoring, disputes with member voting and quorum rules. |
| **AI / CV pipeline** | Frame extraction, discipline hooks, HUD ticks, event detection-wired to scoring and UI logs. |
| **LLM / vision AI** | Optional, for example **Ollama** (e.g. LLaVA): frames → JSON for discipline classification and per-tick events; Dota 2 stays CV-first with LLM fallbacks. |

---

## Architecture

```text
┌─────────────┐     REST + WS      ┌──────────────┐     extract / detect     ┌─────────────┐
│  Next.js UI │ ◄────────────────► │ FastAPI API  │ ───────────────────────► │ CV / OCR /  │
│  (orchestr.)│   playback-sync    │ SQLite + JWT │                          │  pipeline   │
└─────────────┘                    └──────────────┘                          └─────────────┘
       │                                    │
       │  WebSocket: lobby, pipeline HUD,   │
       │  scores, leaderboard, disputes     │
       └────────────────────────────────────┘
```

1. **Ingest** - video URL, playback position, stream metadata.  
2. **Detect** - HUD / event signals from the vision pipeline.  
3. **Validate** - confidence and structural checks.  
4. **Score** - server-side ledger and resolution.  
5. **Broadcast** - typed events to all connected clients.

---

## Tech Stack

- **Backend:** Python 3.11+, FastAPI, SQLAlchemy, SQLite, WebSocket, JWT.  
- **Frontend:** Node.js 18+, Next.js (App Router), React, Tailwind CSS.  
- **Tooling (optional):** ffmpeg, yt-dlp, Ollama-depending on environment and features enabled.

---

## LLM & AI in detection

**Yes - you can plug in LLM / multimodal models today.** The backend already routes **extracted frames** to a **local Ollama** instance and asks for **structured JSON** (vision + text prompt), then feeds the result into the same scoring and WebSocket pipeline as classical CV.

**How it works (current code):**

1. **Run Ollama** with a **vision-capable** model (e.g. LLaVA-class weights pulled via `ollama pull …`).  
2. Point the API at it with **`OLLAMA_URL`** or **`OLLAMA_HOST`** (default `http://127.0.0.1:11434`).  
3. Choose the model with **`OLLAMA_VISION_MODEL`** (default `llava`). Optional: **`OLLAMA_TIMEOUT_SEC`** for slow GPUs.  
4. Implementation lives in **`backend/app/services.py`**: `call_ollama_vision_json` (HTTP to `/api/chat` then `/api/generate`), **`classify_frame_with_ollama`** for **discipline** from a still frame, and **`detect_events_from_frame_with_ollama`** for **per-tick state + `changes`** on non–Dota-2 disciplines (prompts include markers and event types from `disciplines` config).  
5. **Dota 2** is optimised for a **CV-first hot path** (OpenCV HUD reader); LLM is used where the code falls back or narrows prompts (e.g. cropped HUD, timeouts)-so you can keep deterministic CV for latency and still use a model for ambiguity or new sports.

**How to extend:** add or adjust a discipline in **`backend/app/disciplines.py`**, then extend prompts / parsing in **`services.py`** (or introduce a small adapter module) so new games get the same JSON contract (`current_state`, `changes`, etc.). For production you could swap Ollama for another HTTP vision API using the same pattern.

---

## Repository Layout

| Path | Purpose |
|------|---------|
| `backend/` | API, persistence, pipeline orchestration, WebSocket hub. |
| `frontend/` | Lobby UI, video embeds, playback sync client, realtime UX. |
| `spec/` | Requirements and design notes (`spec/README.md`). |
| `for_tests/` | Experiments and debugging scripts before promoting to production paths. |
| `learning/` | Datasets and training-adjacent assets for CV/OCR iteration. |

---

## Quick Start

### Backend

**ffmpeg** and **ffprobe** are required for frame extraction. They are **not** installed via `pip` (they are standalone binaries). Do **not** commit them to Git (GitHub rejects files **> 100MB**). Optional local drop: `backend/tools/ffmpeg/bin/` - see [`backend/tools/ffmpeg/README.md`](backend/tools/ffmpeg/README.md).

#### Installing ffmpeg

**Windows (winget, recommended)**

```powershell
winget install Gyan.FFmpeg
```

Restart the terminal or IDE so `PATH` updates, then verify:

```powershell
ffmpeg -version
ffprobe -version
```

**Ubuntu / Debian**

```bash
sudo apt update
sudo apt install -y ffmpeg
ffmpeg -version
ffprobe -version
```

#### If `ffmpeg` is not on `PATH`

Set **`FFMPEG_PATH`** (or **`FFMPEG_BINARY`**) to the full path of the `ffmpeg` executable. Example - current shell only:

```powershell
# Windows PowerShell
$env:FFMPEG_PATH = "C:\path\to\ffmpeg.exe"
```

```bash
# Linux / macOS
export FFMPEG_PATH="/usr/bin/ffmpeg"
```

Then start the backend as usual.

```bash
cd backend
py -m pip install -r requirements.txt
py run.py
```

Health check:

```bash
curl http://localhost:8088/health
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000). The UI expects the API at **`http://127.0.0.1:8088`** by default (see `frontend` env / `NEXT_PUBLIC_*` if you override).

---

## Demo Flow

1. Register and sign in.  
2. Join the lobby and set a video URL (YouTube, Rutube, or local test URL as documented in-app).  
3. Wait for discipline detection and prediction templates.  
4. Submit a prediction on the timeline.  
5. Watch stream logs, score updates, and leaderboard changes.  
6. Optionally open a **dispute** on a resolved event and run a **confirm / reject** vote with other members.

---

## Release Metadata

Frame extraction and HUD-vision pipeline versioning lives in `backend/app/services.py` (`FRAME_EXTRACT_BUILD`, `FRAME_EXTRACT_BUILT_AT`).

**Current documented build:** `108` · **Built at (local wall time + offset, ISO-8601):** `2026-04-03T22:56:12+11:00`

Whenever you bump `FRAME_EXTRACT_BUILD` after changing frame extraction or HUD-vision logic, set `FRAME_EXTRACT_BUILT_AT` to **right then**-your **current local date-time** and **timezone offset** (not a placeholder). Keep this README line **identical** to the string in `services.py`.

Examples: PowerShell `(Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")` (offset may include a colon); Python `datetime.now().astimezone().isoformat(timespec="seconds")`.

---

## Constraints & Notes

- Detection quality depends on stream resolution and HUD readability.  
- New disciplines extend through `backend/app/disciplines.py` and related pipeline configuration.  
- The project prioritises **fast iteration** and **observable invariants** (logs, HUD ticks, clear API boundaries).  
- If **`ffmpeg.exe` / `ffprobe.exe` were ever committed**, GitHub may still reject `git push` until those blobs are **removed from the entire Git history** (e.g. [`git filter-repo`](https://github.com/newren/git-filter-repo) on `backend/tools/ffmpeg/bin/`, then a coordinated **`git push --force`**). `.gitignore` alone does not rewrite past commits.

---

## Documentation

- **Frontend-specific:** [`frontend/README.md`](frontend/README.md)  
- **Product / roadmap:** [`spec/README.md`](spec/README.md)
