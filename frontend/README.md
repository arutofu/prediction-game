# Frontend — Prediction Game UI

Next.js (App Router) client for a **multiplayer prediction lobby** on a **synchronised** video stream. The UI is the **control plane** for the backend AI/CV pipeline: it keeps playback state aligned with the server, renders real-time events, and exposes telemetry so operators can trust what the pipeline is doing.

---

## Responsibilities

- Authentication (JWT), lobby membership, ready / countdown flow.  
- Video source configuration (YouTube, Rutube, local test URLs).  
- **Playback sync** to `POST /lobby/playback-sync` (ticks vs explicit commands, mode-aware).  
- WebSocket-driven updates: lobby, discipline, HUD ticks, events, scores, leaderboard, disputes.  
- Timeline UX: 30-second windows, offset sliders, visual score bands.  
- **Live (`live_locked`)** UX: custom chrome (e.g. mute, fullscreen) without relying on native controls where disabled; no play/pause affordance (treated as a live broadcast).

---

## Run Locally

```bash
npm install
npm run dev
```

[http://localhost:3000](http://localhost:3000)

Run the FastAPI backend on **`http://127.0.0.1:8088`** first. If ports or hosts differ, set the appropriate `NEXT_PUBLIC_*` variables (see Next.js env conventions).

---

## Key Modules

| File | Role |
|------|------|
| `src/app/page.tsx` | Main lobby shell, API calls, WebSocket wiring, predictions and disputes UI. |
| `src/app/VideoEmbedWithPlaybackSync.tsx` | Embeds, `playbackMode` (`video` \| `live_locked`), mirror from peers, sync cadence. |

---

## WebSocket Event Types (representative)

`lobby_state_updated` · `discipline_detected` · `pipeline_hud_tick` · `event_detected` · `score_updated` · `leaderboard_updated` — plus dispute-related payloads as implemented server-side.

---

## Engineering Notes

- Prefer **visible feedback** for any new pipeline-facing feature (logs, HUD ticks, toasts).  
- Keep **playback** and **layout** concerns inside the video component so `aspect-video` and overlay alignment stay consistent.  
- Do not commit secrets; use `.env.local` (ignored by git).

---

## Parent Project

See the repository root [`README.md`](../README.md) for architecture, stack, and release metadata.
