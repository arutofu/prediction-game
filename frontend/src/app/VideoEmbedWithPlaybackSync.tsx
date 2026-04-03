"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { getOrCreatePlaybackClientId } from "../lib/playbackClientId";

export type RemotePlaybackMirror = {
  seq: number;
  position_sec: number;
  is_playing: boolean;
  source_client_id: string;
};

type YTPlayer = {
  getCurrentTime: () => number;
  getDuration: () => number;
  getPlayerState: () => number;
  seekTo: (seconds: number, allowSeekAhead?: boolean) => void;
  playVideo: () => void;
  pauseVideo: () => void;
  mute: () => void;
  unMute: () => void;
  isMuted: () => boolean;
  getVolume: () => number;
  destroy: () => void;
};

declare global {
  interface Window {
    YT?: {
      Player: new (
        elementId: string,
        options: {
          events?: {
            onReady?: (e: { target: YTPlayer }) => void;
            onStateChange?: (e: { data: number; target: YTPlayer }) => void;
          };
        }
      ) => YTPlayer;
    };
    onYouTubeIframeAPIReady?: () => void;
  }
}

const YT_STATE_PLAYING = 1;
const YT_STATE_PAUSED = 2;
const YT_STATE_BUFFERING = 3;

type Props = {
  videoUrl: string;
  token: string | null;
  apiBase: string;
  playbackMode?: "live_locked" | "video";
  onPositionChange?: (sec: number, durationSec: number | null) => void;
  seekToSec?: number | null;
  /** Remote play/pause/seek from other lobby members (via WebSocket). */
  remotePlayback?: RemotePlaybackMirror | null;
};

function extractYoutubeIdFromUrl(url: string): string | null {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    if (host.includes("youtu.be")) {
      return parsed.pathname.slice(1).split("/")[0] || null;
    }
    if (host.includes("youtube.com")) {
      return parsed.searchParams.get("v");
    }
    return null;
  } catch {
    return null;
  }
}

function extractRutubeEmbedPath(url: string): string | null {
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    if (host.includes("rutube.ru")) {
      const m = parsed.pathname.match(/\/video\/([a-zA-Z0-9_-]+)/);
      if (m?.[1]) return m[1];
    }
    if (host.includes("rutube.sport")) {
      const parts = parsed.pathname.split("/").filter(Boolean);
      const slug = parts[parts.length - 1];
      return slug || null;
    }
    return null;
  } catch {
    return null;
  }
}

function videoKind(url: string): "youtube" | "rutube" | "local" | null {
  try {
    const u = new URL(url);
    const h = u.hostname.toLowerCase();
    if ((h === "localhost" || h === "127.0.0.1") && u.pathname.startsWith("/media/")) {
      return "local";
    }
    if (h.includes("youtube.com") || h.includes("youtu.be")) return "youtube";
    if (h.includes("rutube.ru") || h.includes("rutube.sport")) return "rutube";
  } catch {
    /* noop */
  }
  return null;
}

export function VideoEmbedWithPlaybackSync({
  videoUrl,
  token,
  apiBase,
  playbackMode = "video",
  onPositionChange,
  seekToSec,
  remotePlayback,
}: Props) {
  const isLiveLocked = playbackMode === "live_locked";
  const kind = videoKind(videoUrl);
  const ytId = kind === "youtube" ? extractYoutubeIdFromUrl(videoUrl) : null;
  const rutubeId = kind === "rutube" ? extractRutubeEmbedPath(videoUrl) : null;

  const [ytApiReady, setYtApiReady] = useState(false);
  const playerRef = useRef<YTPlayer | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const rutubeFrameRef = useRef<HTMLIFrameElement | null>(null);
  const rutubeTimeRef = useRef<number>(0);
  const rutubeDurationRef = useRef<number | null>(null);
  const rutubePlayingRef = useRef(true);
  const lastSentRef = useRef<number>(-1);
  const lastPlayingSentRef = useRef<boolean | null>(null);
  const lastAppliedSeekRef = useRef<number>(-1);
  const clientIdRef = useRef<string>("");
  const syncInFlightRef = useRef(false);
  const queuedSyncRef = useRef<{ sec: number; isPlaying: boolean } | null>(null);
  const suppressPlaybackSendUntilRef = useRef(0);
  const appliedRemoteSeqRef = useRef(0);
  const hasUserInteractedRef = useRef(false);
  const playerContainerRef = useRef<HTMLDivElement | null>(null);
  const [liveBarTick, setLiveBarTick] = useState(0);

  useEffect(() => {
    clientIdRef.current = getOrCreatePlaybackClientId();
  }, []);
  useEffect(() => {
    const mark = () => {
      hasUserInteractedRef.current = true;
    };
    if (typeof window === "undefined") return;
    window.addEventListener("pointerdown", mark, { once: true, capture: true });
    window.addEventListener("keydown", mark, { once: true, capture: true });
    return () => {
      window.removeEventListener("pointerdown", mark, { capture: true } as any);
      window.removeEventListener("keydown", mark, { capture: true } as any);
    };
  }, []);

  const sendPosition = useCallback(
    async (
      sec: number,
      isPlaying: boolean,
      mode: "tick" | "command" = "tick",
      skipSuppress = false
    ) => {
      if (!token || !Number.isFinite(sec) || sec < 0) return;
      if (!clientIdRef.current) return;
      if (
        !skipSuppress &&
        typeof window !== "undefined" &&
        Date.now() < suppressPlaybackSendUntilRef.current
      )
        return;
      const rounded = Math.floor(sec * 10) / 10;
      const posChanged = Math.abs(rounded - lastSentRef.current) >= 0.8 || lastSentRef.current < 0;
      const playingChanged = lastPlayingSentRef.current !== isPlaying;
      if (!posChanged && !playingChanged) return;
      lastPlayingSentRef.current = isPlaying;
      const postSync = async (
        value: number,
        playing: boolean,
        m: "tick" | "command",
        bypass: boolean
      ) => {
        syncInFlightRef.current = true;
        lastSentRef.current = value;
        const controller = new AbortController();
        const timeoutId = window.setTimeout(() => controller.abort(), 4000);
        try {
          await fetch(`${apiBase}/lobby/playback-sync`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Authorization: `Bearer ${token}`,
            },
            body: JSON.stringify({
              position_sec: value,
              client_id: clientIdRef.current,
              is_playing: playing,
              mode: m,
            }),
            signal: controller.signal,
          });
        } catch {
          // Allow re-send on transient failures.
          lastSentRef.current = -1;
        } finally {
          window.clearTimeout(timeoutId);
          syncInFlightRef.current = false;
          const queued = queuedSyncRef.current;
          queuedSyncRef.current = null;
          if (
            queued &&
            (Math.abs(queued.sec - value) >= 0.2 || queued.isPlaying !== playing)
          ) {
            void postSync(queued.sec, queued.isPlaying, mode, bypass);
          }
        }
      };

      if (syncInFlightRef.current) {
        queuedSyncRef.current = { sec: rounded, isPlaying };
        return;
      }
      void postSync(rounded, isPlaying, mode, skipSuppress);
    },
    [apiBase, token]
  );

  useEffect(() => {
    lastSentRef.current = -1;
    lastPlayingSentRef.current = null;
    rutubePlayingRef.current = true;
    syncInFlightRef.current = false;
    queuedSyncRef.current = null;
    appliedRemoteSeqRef.current = 0;
  }, [videoUrl, token]);

  useEffect(() => {
    if (!isLiveLocked) return;
    const id = window.setInterval(() => setLiveBarTick((n) => n + 1), 400);
    return () => window.clearInterval(id);
  }, [isLiveLocked]);

  const readLiveMuted = useCallback((): boolean => {
    void liveBarTick;
    if (kind === "local" && videoRef.current) return videoRef.current.muted;
    if (kind === "youtube" && playerRef.current) {
      try {
        return playerRef.current.isMuted() || playerRef.current.getVolume() === 0;
      } catch {
        return false;
      }
    }
    return false;
  }, [kind, liveBarTick]);

  const onLiveMuteToggle = useCallback(() => {
    if (kind === "local" && videoRef.current) {
      const el = videoRef.current;
      el.muted = !el.muted;
      setLiveBarTick((n) => n + 1);
      return;
    }
    if (kind === "youtube" && playerRef.current) {
      try {
        const p = playerRef.current;
        if (p.isMuted() || p.getVolume() === 0) p.unMute();
        else p.mute();
        setLiveBarTick((n) => n + 1);
      } catch {
        /* noop */
      }
    }
  }, [kind]);

  const onLiveFullscreen = useCallback(() => {
    const root = playerContainerRef.current;
    if (!root) return;
    const doc = document;
    if (!doc.fullscreenElement) void root.requestFullscreen?.().catch(() => {});
    else void doc.exitFullscreen?.().catch(() => {});
  }, []);

  useEffect(() => {
    if (kind !== "youtube") return;
    if (typeof window === "undefined") return;
    if (window.YT?.Player) {
      // Avoid setting state synchronously inside an effect body.
      queueMicrotask(() => setYtApiReady(true));
      return;
    }
    const prev = window.onYouTubeIframeAPIReady;
    window.onYouTubeIframeAPIReady = () => {
      prev?.();
      setYtApiReady(true);
    };
    const tag = document.createElement("script");
    tag.src = "https://www.youtube.com/iframe_api";
    tag.async = true;
    document.head.appendChild(tag);
    return () => {
      window.onYouTubeIframeAPIReady = prev;
    };
  }, [kind]);

  useEffect(() => {
    if (kind !== "youtube" || !ytApiReady || !ytId) return;
    const iframeId = "lobby-yt-embed";
    let destroyed = false;
    const t = window.setTimeout(() => {
      if (destroyed || !window.YT?.Player) return;
      try {
        const p = new window.YT.Player(iframeId, {
          events: {
            onReady: (e) => {
              playerRef.current = e.target;
            },
            onStateChange: (e) => {
              try {
                const target = e.target;
                const st = target.getPlayerState();
                if (st === YT_STATE_PLAYING || st === YT_STATE_PAUSED || st === YT_STATE_BUFFERING) {
                  const cur = target.getCurrentTime();
                  if (Number.isFinite(cur) && cur >= 0) {
                    const playingState = st === YT_STATE_PLAYING || st === YT_STATE_BUFFERING;
                    void sendPosition(cur, playingState, "command");
                  }
                }
              } catch {
                /* noop */
              }
            },
          },
        });
        playerRef.current = p;
      } catch {
        /* iframe API race */
      }
    }, 400);
    return () => {
      destroyed = true;
      window.clearTimeout(t);
      try {
        playerRef.current?.destroy();
      } catch {
        /* noop */
      }
      playerRef.current = null;
    };
  }, [kind, ytApiReady, ytId, videoUrl, sendPosition]);

  useEffect(() => {
    if (!token) return;
    const id = window.setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState !== "visible") return;
      if (Date.now() < suppressPlaybackSendUntilRef.current) return;
      if (kind === "local" && videoRef.current) {
        const el = videoRef.current;
        if (!Number.isFinite(el.currentTime) || el.currentTime < 0) return;
        const cur = el.currentTime;
        let dur: number | undefined;
        try {
          dur = el.duration;
        } catch {
          dur = undefined;
        }
        const maxWall = 8 * 3600;
        let pos = cur;
        if (typeof dur === "number" && dur > 0 && Number.isFinite(dur)) {
          pos = Math.min(Math.max(0, cur), Math.max(0, dur - 0.5));
        } else {
          pos = Math.min(Math.max(0, cur), maxWall);
        }
        const isPlaying = !el.paused && !el.ended && el.readyState >= 2;
        onPositionChange?.(pos, typeof dur === "number" && Number.isFinite(dur) && dur > 0 ? dur : null);
        void sendPosition(pos, isPlaying, "tick");
        return;
      }
      if (kind === "youtube" && playerRef.current) {
        try {
          const st = playerRef.current.getPlayerState();
          if (st === YT_STATE_PLAYING || st === YT_STATE_PAUSED || st === YT_STATE_BUFFERING) {
            const cur = playerRef.current.getCurrentTime();
            let dur: number | undefined;
            try {
              dur = playerRef.current.getDuration();
            } catch {
              dur = undefined;
            }
            const maxWall = 8 * 3600;
            let pos = cur;
            if (typeof dur === "number" && dur > 0 && Number.isFinite(dur)) {
              pos = Math.min(Math.max(0, cur), Math.max(0, dur - 0.5));
            } else {
              pos = Math.min(Math.max(0, cur), maxWall);
            }
            if (!Number.isFinite(pos) || pos < 0) return;
            onPositionChange?.(pos, typeof dur === "number" && Number.isFinite(dur) && dur > 0 ? dur : null);
            const playingState = st === YT_STATE_PLAYING || st === YT_STATE_BUFFERING;
            void sendPosition(pos, playingState, "tick");
          }
        } catch {
          /* noop */
        }
      }
      if (kind === "rutube" && rutubeTimeRef.current > 0) {
        onPositionChange?.(rutubeTimeRef.current, rutubeDurationRef.current);
        void sendPosition(rutubeTimeRef.current, rutubePlayingRef.current, "tick");
      }
    }, 1200);
    return () => window.clearInterval(id);
  }, [kind, token, sendPosition, onPositionChange]);

  // For local video: after user seeks (drag scrub / jump), send playback position immediately.
  // This prevents backend from temporarily analysing frames at old/default positions.
  useEffect(() => {
    if (kind !== "local") return;
    if (!token) return;
    const el = videoRef.current;
    if (!el) return;

    const sendNow = () => {
      const cur = el.currentTime;
      if (!Number.isFinite(cur) || cur < 0) return;
      const playing = !el.paused && !el.ended && el.readyState >= 2;
      void sendPosition(cur, playing, "command");
    };

    el.addEventListener("seeked", sendNow);
    el.addEventListener("seeking", sendNow);
    el.addEventListener("play", sendNow);
    el.addEventListener("pause", sendNow);
    return () => {
      el.removeEventListener("seeked", sendNow);
      el.removeEventListener("seeking", sendNow);
      el.removeEventListener("play", sendNow);
      el.removeEventListener("pause", sendNow);
    };
  }, [kind, token, sendPosition]);

  useEffect(() => {
    if (kind !== "rutube") return;
    const onMsg = (e: MessageEvent) => {
      if (typeof e.origin === "string" && !e.origin.includes("rutube")) return;
      let d: unknown = e.data;
      if (typeof d === "string") {
        try {
          d = JSON.parse(d);
        } catch {
          return;
        }
      }
      if (!d || typeof d !== "object") return;
      const o = d as Record<string, unknown>;
      const pick = (x: unknown): number | null =>
        typeof x === "number" && Number.isFinite(x) && x >= 0 ? x : null;
      const t =
        pick(o.currentTime) ??
        pick(o.time) ??
        pick(o.current) ??
        pick(o.position) ??
        pick(o.playedSeconds);
      if (t !== null) rutubeTimeRef.current = t;
      if (typeof o.paused === "boolean") rutubePlayingRef.current = !o.paused;
      if (typeof o.isPlaying === "boolean") rutubePlayingRef.current = o.isPlaying;
      if (typeof o.playing === "boolean") rutubePlayingRef.current = o.playing;
      const durationCandidate = pick(o.duration) ?? pick(o.totalDuration);
      if (durationCandidate !== null) rutubeDurationRef.current = durationCandidate;
      const nested = o.data;
      if (nested && typeof nested === "object") {
        const n = nested as Record<string, unknown>;
        const t2 = pick(n.currentTime) ?? pick(n.time);
        if (t2 !== null) rutubeTimeRef.current = t2;
        if (typeof n.paused === "boolean") rutubePlayingRef.current = !n.paused;
        if (typeof n.isPlaying === "boolean") rutubePlayingRef.current = n.isPlaying;
        if (typeof n.playing === "boolean") rutubePlayingRef.current = n.playing;
        const d2 = pick(n.duration) ?? pick(n.totalDuration);
        if (d2 !== null) rutubeDurationRef.current = d2;
      }
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [kind]);

  /** Apply play/pause/seek from another lobby client (WS mirror). */
  useEffect(() => {
    if (!remotePlayback) return;
    if (!clientIdRef.current) return;
    if (remotePlayback.source_client_id === clientIdRef.current) return;
    if (remotePlayback.seq <= appliedRemoteSeqRef.current) return;

    const cmd = remotePlayback;
    const run = (): boolean => {
      const pos = cmd.position_sec;
      const playing = cmd.is_playing;
      if (!Number.isFinite(pos) || pos < 0) return false;
      if (kind === "youtube" && !playerRef.current) return false;
      if (kind === "local" && !videoRef.current) return false;
      if (kind === "rutube" && !rutubeFrameRef.current?.contentWindow) return false;

      suppressPlaybackSendUntilRef.current = Date.now() + 480;
      const rounded = Math.floor(pos * 10) / 10;
      lastSentRef.current = rounded;
      lastPlayingSentRef.current = playing;
      lastAppliedSeekRef.current = rounded;

      if (kind === "local" && videoRef.current) {
        const el = videoRef.current;
        el.currentTime = pos;
        if (hasUserInteractedRef.current) {
          if (playing) void el.play().catch(() => {});
          else el.pause();
        }
      } else if (kind === "youtube" && playerRef.current) {
        const p = playerRef.current;
        try {
          p.seekTo(pos, true);
          if (hasUserInteractedRef.current) {
            if (playing) p.playVideo();
            else p.pauseVideo();
          }
        } catch {
          /* noop */
        }
      } else if (kind === "rutube" && rutubeFrameRef.current?.contentWindow) {
        const w = rutubeFrameRef.current.contentWindow;
        try {
          w.postMessage({ type: "player:seek", data: { time: pos } }, "*");
          if (playing) {
            w.postMessage({ type: "player:play" }, "*");
          } else {
            w.postMessage({ type: "player:pause" }, "*");
          }
        } catch {
          /* noop */
        }
      }

      appliedRemoteSeqRef.current = cmd.seq;
      return true;
    };

    if (run()) return;
    const iv = window.setInterval(() => {
      if (run()) window.clearInterval(iv);
    }, 120);
    const to = window.setTimeout(() => window.clearInterval(iv), 10_000);
    return () => {
      window.clearInterval(iv);
      window.clearTimeout(to);
    };
  }, [remotePlayback, kind]);

  useEffect(() => {
    if (seekToSec == null || !Number.isFinite(seekToSec) || seekToSec < 0) return;
    if (Math.abs(seekToSec - lastAppliedSeekRef.current) < 0.25) return;
    lastAppliedSeekRef.current = seekToSec;
    if (kind === "local" && videoRef.current) {
      videoRef.current.currentTime = seekToSec;
      return;
    }
    if (kind === "youtube" && playerRef.current) {
      try {
        playerRef.current.seekTo(seekToSec, true);
      } catch {
        /* noop */
      }
      return;
    }
    if (kind === "rutube" && rutubeFrameRef.current?.contentWindow) {
      try {
        rutubeFrameRef.current.contentWindow.postMessage({ type: "player:seek", data: { time: seekToSec } }, "*");
      } catch {
        /* noop */
      }
    }
  }, [kind, seekToSec]);

  /** Панель поверх низа видео, не в потоке — иначе aspect-video сжимает плеер и ломает object-fit. */
  const liveLockedChrome =
    isLiveLocked &&
    kind &&
    (kind === "local" || kind === "youtube" || kind === "rutube") ? (
      <div className="pointer-events-auto absolute bottom-0 left-0 right-0 z-30 bg-slate-900/95 text-xs text-slate-200 border-t border-slate-700 shadow-[0_-6px_20px_rgba(0,0,0,0.35)]">
        <div className="flex flex-wrap items-center gap-2 px-2 py-1.5">
          {(kind === "local" || kind === "youtube") && (
            <button
              type="button"
              className="rounded-md border border-slate-600 bg-slate-800 px-2.5 py-1 hover:bg-slate-700"
              onClick={onLiveMuteToggle}
            >
              {readLiveMuted() ? "Звук" : "Без звука"}
            </button>
          )}
          <button
            type="button"
            className="rounded-md border border-slate-600 bg-slate-800 px-2.5 py-1 hover:bg-slate-700"
            onClick={onLiveFullscreen}
          >
            Полный экран
          </button>
          {(kind === "youtube" || kind === "rutube") && (
            <span className="text-[10px] text-slate-500">
              Качество — в меню плеера (шестерёнка / три точки)
            </span>
          )}
        </div>
        {kind === "local" ? (
          <p className="border-t border-slate-800/80 px-2 py-0.5 text-[10px] text-slate-500 leading-snug">
            Прямой эфир: звук и полный экран — в панели снизу; перемотка отключена.
          </p>
        ) : null}
        {kind === "rutube" ? (
          <p className="border-t border-slate-800/80 px-2 py-0.5 text-[10px] text-slate-500 leading-snug">
            Rutube: синхронизация через postMessage, если плеер не шлёт время — откройте вкладку с YouTube или дождитесь
            запасного режима на бэкенде.
          </p>
        ) : null}
      </div>
    ) : null;

  if (kind === "local" && videoUrl) {
    return (
      <div ref={playerContainerRef} className="relative flex h-full w-full min-h-0 flex-col">
        <div className="relative min-h-0 flex-1 w-full overflow-hidden">
          <video
            ref={videoRef}
            className={
              isLiveLocked
                ? "absolute inset-0 h-full w-full bg-black object-contain"
                : "h-full w-full min-h-0 bg-black object-contain"
            }
            src={videoUrl}
            controls={!isLiveLocked}
            playsInline
            onSeeking={() => {
              if (isLiveLocked && videoRef.current && Number.isFinite(lastSentRef.current) && lastSentRef.current >= 0) {
                videoRef.current.currentTime = lastSentRef.current;
              }
            }}
          />
          {liveLockedChrome}
        </div>
        {!isLiveLocked ? (
          <p className="shrink-0 px-1 py-0.5 text-[10px] text-slate-500">
            Локальный файл — позиция и play/pause синхронизируются с остальными игроками в лобби.
          </p>
        ) : null}
      </div>
    );
  }

  if (!kind || (kind === "youtube" && !ytId) || (kind === "rutube" && !rutubeId)) {
    return (
      <div className="h-full w-full grid place-items-center text-sm text-amber-300 px-4 text-center">
        Не удалось встроить видео по ссылке. Проверьте формат URL.
      </div>
    );
  }

  const origin = typeof window !== "undefined" ? window.location.origin : "";

  if (kind === "youtube") {
    const src = `https://www.youtube.com/embed/${ytId}?enablejsapi=1&origin=${encodeURIComponent(origin)}`;
    return (
      <div ref={playerContainerRef} className="relative flex h-full w-full min-h-0 flex-col">
        <div className="relative min-h-0 flex-1 w-full overflow-hidden">
          <iframe
            id="lobby-yt-embed"
            title="YouTube video"
            src={src}
            className={
              isLiveLocked
                ? "absolute inset-0 h-full w-full border-0"
                : "h-full w-full min-h-0 border-0"
            }
            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
          />
          {liveLockedChrome}
        </div>
      </div>
    );
  }

  const rutubeSrc = `https://rutube.ru/play/embed/${rutubeId}`;
  return (
    <div ref={playerContainerRef} className="relative flex h-full w-full min-h-0 flex-col">
      <div className="relative min-h-0 flex-1 w-full overflow-hidden">
        <iframe
          ref={rutubeFrameRef}
          title="Rutube video"
          src={rutubeSrc}
          className={
            isLiveLocked
              ? "absolute inset-0 h-full w-full border-0"
              : "h-full w-full min-h-0 flex-1 border-0"
          }
          allow="autoplay; encrypted-media; picture-in-picture"
        />
        {liveLockedChrome}
      </div>
      {!isLiveLocked ? (
        <p className="shrink-0 px-1 py-0.5 text-[10px] text-slate-500">
          Rutube: синхронизация через postMessage, если плеер не шлёт время — откройте вкладку с YouTube или дождитесь
          запасного режима на бэкенде.
        </p>
      ) : null}
    </div>
  );
}
