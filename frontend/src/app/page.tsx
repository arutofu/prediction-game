"use client";

import { type CSSProperties, FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getOrCreatePlaybackClientId } from "../lib/playbackClientId";
import { VideoEmbedWithPlaybackSync, type RemotePlaybackMirror } from "./VideoEmbedWithPlaybackSync";

type AuthMode = "login" | "register";
type LobbyMode = "live_locked" | "video";

type LobbyCard = {
  lobby_id: string;
  name: string;
  max_players: number;
  players_count: number;
  ready_count: number;
  status: string;
  playback_mode: LobbyMode;
  playing_for_sec: number;
  can_join: boolean;
};

type Prediction = {
  prediction_id: string;
  title: string;
  event_type: string;
};

type LeaderboardRow = {
  rank: number;
  nickname: string;
  score: number;
};

type StreamLogRow = {
  seq: number;
  at: string;
  line: string;
};

type RecentPrediction = {
  submission_id: string;
  nickname: string;
  prediction_title: string;
  answer: string;
  created_at: string;
  points_awarded?: number | null;
  event_time_seconds?: number | null;
  abs_error_seconds?: number | null;
  resolution_status?: string;
  /** From server when this submission has any dispute row */
  dispute_status?: string | null;
  dispute_id?: string | null;
};

type DisputeRow = {
  dispute_id: string;
  submission_id: string;
  prediction_title: string;
  nickname: string;
  status: "open" | "voting" | "confirmed" | "rejected" | string;
  awarded_delta: number;
  proposed_delta?: number | null;
  event_video_time_seconds?: number | null;
  confirm_votes: number;
  reject_votes: number;
  required_votes: number;
  my_vote?: "confirm" | "reject" | null;
  is_initiator?: boolean;
  created_at?: string | null;
};

type Dota2HudBar = {
  scoreRadiant: number | null;
  scoreDire: number | null;
  gameClockSec: number | null;
};

type KillfeedTrack = {
  track_id: number;
  bbox: [number, number, number, number];
  state: "candidate" | "emitted" | string;
  emitted_once: boolean;
  hash?: string;
  text?: string;
};

type HudZone = {
  key: string;
  label: string;
  x: number;
  y: number;
  w: number;
  h: number;
  colorClass: string;
};

// Mirrors backend/app/hud_mappings/dota2_hud.json (reference 1920x1080).
const DOTA2_HUD_ZONES: HudZone[] = [
  {
    key: "score_left",
    label: "",
    x: 868 / 1920,
    y: 8 / 1080,
    w: 40 / 1920,
    h: 24 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "timer",
    label: "Timer",
    x: 919 / 1920,
    y: 0 / 1080,
    w: 79 / 1920,
    h: 50 / 1080,
    colorClass: "border-amber-300",
  },
  {
    key: "score_right",
    label: "",
    x: 1010 / 1920,
    y: 8 / 1080,
    w: 40 / 1920,
    h: 24 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_left_1",
    label: "Kills",
    x: 565 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_left_2",
    label: "Kills",
    x: 625 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_left_3",
    label: "Kills",
    x: 685 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_left_4",
    label: "Kills",
    x: 745 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_left_5",
    label: "Kills",
    x: 805 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_right_1",
    label: "Kills",
    x: 1065 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_right_2",
    label: "Kills",
    x: 1125 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_right_3",
    label: "Kills",
    x: 1185 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_right_4",
    label: "Kills",
    x: 1245 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kills_right_5",
    label: "Kills",
    x: 1305 / 1920,
    y: 43 / 1080,
    w: 45 / 1920,
    h: 20 / 1080,
    colorClass: "border-lime-400",
  },
  {
    key: "kill_feed",
    label: "Kill feed",
    x: 28 / 1920,
    y: 409 / 1080,
    w: 634 / 1920,
    h: 324 / 1080,
    colorClass: "border-cyan-300",
  },
];

/** Оверлей зон HUD и блок «Kills: N» (отладка). `false` — скрыто в UI; код и разметка сохраняются. */
const DOTA2_HUD_DEBUG_VISIBLE = false;

function formatDotaHudScore(v: number | null | undefined): string {
  if (v === null || v === undefined || v < 0) return "—";
  return String(v);
}

function formatDotaHudClock(sec: number | null | undefined): string {
  if (sec === null || sec === undefined || sec < 0) return "—:—";
  const s = Math.floor(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  if (h > 0) {
    return `${h}:${m.toString().padStart(2, "0")}:${ss.toString().padStart(2, "0")}`;
  }
  return `${m}:${ss.toString().padStart(2, "0")}`;
}

/**
 * Локальный backend: `py run.py` слушает :8088 по умолчанию.
 * Переменные NEXT_PUBLIC_* в системе/терминале часто перебивают .env.local и дают неверный порт.
 * Для другого порта поменяйте строки ниже и задайте `set PORT=...` для backend.
 */

function clientVideoUrlLooksValid(raw: string): boolean {
  const url = raw.trim();
  if (!url || !/^https?:\/\//i.test(url)) return false;
  try {
    const u = new URL(url);
    return Boolean(u.hostname);
  } catch {
    return false;
  }
}

function clampLobbyMaxPlayers(n: number): number {
  if (!Number.isFinite(n)) return 4;
  return Math.max(2, Math.min(10, Math.round(n)));
}

/** Подсказка для «Режим воспроизведения» (title на кнопке «?»). */
const PLAYBACK_MODE_TOOLTIP_TEXT =
  "live_locked — режим стрима: без паузы и перемотки, время как в прямом эфире.\n\nvideo — общий плеер: пауза и перемотка синхронизируются у всех в лобби.";

/** HTTP — по действиям и редкому поллингу; актуальное состояние лобби в основном через WebSocket. */
const API_BASE = "http://127.0.0.1:8088/api/v1";
const WS_BASE = "ws://127.0.0.1:8088/ws/lobby";
/** Без /api/v1 — для подсказки «откройте /health» */
const API_ORIGIN = API_BASE.replace(/\/api\/v1\/?$/i, "").replace(/\/$/, "");
const HEALTH_URL = `${API_ORIGIN}/health`;

export default function Home() {
  const [authMode, setAuthMode] = useState<AuthMode>("login");
  const [nickname, setNickname] = useState("");
  const [password, setPassword] = useState("");
  const [token, setToken] = useState<string | null>(null);
  const [me, setMe] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [notice, setNotice] = useState<string>("");
  const [status, setStatus] = useState<string>("idle");
  const [selectedLobbyId, setSelectedLobbyId] = useState<string>("");
  const [selectedLobbyMode, setSelectedLobbyMode] = useState<LobbyMode>("live_locked");
  const [lobbies, setLobbies] = useState<LobbyCard[]>([]);
  const [lobbyNameDraft, setLobbyNameDraft] = useState("");
  const [lobbyMaxPlayersDraft, setLobbyMaxPlayersDraft] = useState(4);
  const [lobbyModeDraft, setLobbyModeDraft] = useState<LobbyMode>("live_locked");
  const [currentLobbyName, setCurrentLobbyName] = useState("");
  const [lobbyMembers, setLobbyMembers] = useState<
    Array<{
      user_id: string;
      nickname: string;
      is_ready: boolean;
      connection_state: string;
      lobby_score?: number;
    }>
  >([]);
  const [lobbyReadyCount, setLobbyReadyCount] = useState(0);
  const [lobbyCountdownLeft, setLobbyCountdownLeft] = useState<number | null>(null);
  const [activeUsers, setActiveUsers] = useState<number>(0);
  const [videoUrlDraft, setVideoUrlDraft] = useState<string>("");
  const [lobbyVideoUrl, setLobbyVideoUrl] = useState<string>("");
  const [discipline, setDiscipline] = useState<string | null>(null);
  const [predictions, setPredictions] = useState<Prediction[]>([]);
  const [predictionOffsetMap, setPredictionOffsetMap] = useState<Record<string, number>>({});
  const [videoPositionSec, setVideoPositionSec] = useState<number>(0);
  const [timelineAnchorSec, setTimelineAnchorSec] = useState<number>(0);
  const [leaderboard, setLeaderboard] = useState<LeaderboardRow[]>([]);
  const [recentPredictions, setRecentPredictions] = useState<RecentPrediction[]>([]);
  const [events, setEvents] = useState<string[]>([]);
  const [streamLogRows, setStreamLogRows] = useState<StreamLogRow[]>([]);
  const [disputes, setDisputes] = useState<DisputeRow[]>([]);
  /** Последнее состояние HUD с пайплайна (WebSocket pipeline_hud_tick). */
  const [dota2HudBar, setDota2HudBar] = useState<Dota2HudBar>({
    scoreRadiant: null,
    scoreDire: null,
    gameClockSec: null,
  });
  const [dotaKillCounter, setDotaKillCounter] = useState<number>(0);
  const [killfeedTracks, setKillfeedTracks] = useState<KillfeedTrack[]>([]);
  const [zoneFlash, setZoneFlash] = useState<Record<string, boolean>>({});
  const zoneFlashTimersRef = useRef<Record<string, ReturnType<typeof setTimeout> | null>>({});
  const [isReady, setIsReady] = useState(false);
  /** Сеть / backend недоступен (Failed to fetch), не путать с HTTP 4xx внутри ответа */
  const [backendError, setBackendError] = useState("");
  const backendFailStreakRef = useRef(0);
  const backendSuccessStreakRef = useRef(0);
  const streamLogInFlightRef = useRef(false);
  const recentInFlightRef = useRef(false);
  const disciplineRef = useRef<string | null>(null);
  const videoPositionRef = useRef(0);
  const lastLobbyVideoAppliedRef = useRef<string>("");
  const videoApplyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const playbackTabClientIdRef = useRef("");
  const remotePlaybackMirrorSeqRef = useRef(0);
  const playbackModeHelpTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [playbackModeHelpOpen, setPlaybackModeHelpOpen] = useState(false);
  const [remotePlaybackMirror, setRemotePlaybackMirror] = useState<RemotePlaybackMirror | null>(null);
  const [initialPlayback, setInitialPlayback] = useState<{ position_sec: number; is_playing: boolean } | null>(null);

  const handleVideoPlaybackPosition = useCallback((sec: number) => {
    videoPositionRef.current = sec;
    setVideoPositionSec(sec);
  }, []);

  const onPlaybackModeHelpEnter = useCallback(() => {
    if (playbackModeHelpTimerRef.current) clearTimeout(playbackModeHelpTimerRef.current);
    playbackModeHelpTimerRef.current = setTimeout(() => setPlaybackModeHelpOpen(true), 250);
  }, []);

  const onPlaybackModeHelpLeave = useCallback(() => {
    if (playbackModeHelpTimerRef.current) {
      clearTimeout(playbackModeHelpTimerRef.current);
      playbackModeHelpTimerRef.current = null;
    }
    setPlaybackModeHelpOpen(false);
  }, []);

  const clearSessionState = useCallback(() => {
    localStorage.removeItem("token");
    localStorage.removeItem("nickname");
    localStorage.removeItem("selectedLobbyId");
    setToken(null);
    setMe("");
    setPredictions([]);
    setEvents([]);
    setStreamLogRows([]);
    setLeaderboard([]);
    setRecentPredictions([]);
    setDisputes([]);
    setNotice("");
    setDota2HudBar({ scoreRadiant: null, scoreDire: null, gameClockSec: null });
    setKillfeedTracks([]);
    setDotaKillCounter(0);
    setZoneFlash({});
    setStatus("idle");
    setSelectedLobbyId("");
    setSelectedLobbyMode("live_locked");
    setCurrentLobbyName("");
    setLobbies([]);
    setLobbyMembers([]);
    setLobbyReadyCount(0);
    setLobbyCountdownLeft(null);
    setActiveUsers(0);
    setVideoUrlDraft("");
    setLobbyVideoUrl("");
    setDiscipline(null);
    setPredictionOffsetMap({});
    setVideoPositionSec(0);
    setTimelineAnchorSec(0);
    lastLobbyVideoAppliedRef.current = "";
    setBackendError("");
    setRemotePlaybackMirror(null);
    remotePlaybackMirrorSeqRef.current = 0;
  }, []);

  const handleUnauthorized = useCallback(
    (reason?: string) => {
      clearSessionState();
      setError(reason ?? "Сессия истекла. Войдите снова.");
    },
    [clearSessionState]
  );

  useEffect(() => {
    playbackTabClientIdRef.current = getOrCreatePlaybackClientId();
  }, []);

  useEffect(() => {
    disciplineRef.current = discipline;
  }, [discipline]);

  useEffect(() => {
    return () => {
      for (const t of Object.values(zoneFlashTimersRef.current)) {
        if (t) clearTimeout(t);
      }
    };
  }, []);

  const apiGetJson = useCallback(
    async <T,>(path: string, authToken: string, apply: (json: T) => void) => {
      const markBackendOk = () => {
        backendSuccessStreakRef.current += 1;
        backendFailStreakRef.current = 0;
        if (backendSuccessStreakRef.current >= 3) {
          setBackendError((prev) => (prev ? "" : prev));
        }
      };
      const markBackendFail = (message: string) => {
        backendFailStreakRef.current += 1;
        backendSuccessStreakRef.current = 0;
        if (backendFailStreakRef.current >= 2) {
          setBackendError(message);
        }
      };
      try {
        const response = await fetch(`${API_BASE}${path}`, {
          headers: { Authorization: `Bearer ${authToken}` },
        });
        markBackendOk();
        if (response.status === 401) {
          handleUnauthorized();
          return;
        }
        if (!response.ok) return;
        apply((await response.json()) as T);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        markBackendFail(
          `Нет связи с API (сейчас: ${API_BASE}). Проверьте в браузере ${HEALTH_URL} — должно быть {"status":"ok"}. Адрес задаётся в src/app/page.tsx (константа API_BASE).`
        );
      }
    },
    [handleUnauthorized]
  );

  const fetchLobbies = useCallback(
    async (authToken: string) => {
      await apiGetJson<{ items: LobbyCard[] }>("/lobbies", authToken, (json) => setLobbies(json.items ?? []));
    },
    [apiGetJson]
  );

  const fetchLobbySnapshot = useCallback(
    async (authToken: string, lobbyId: string) => {
      try {
        const response = await fetch(`${API_BASE}/lobbies/${encodeURIComponent(lobbyId)}/state`, {
          headers: { Authorization: `Bearer ${authToken}` },
        });
        backendSuccessStreakRef.current += 1;
        backendFailStreakRef.current = 0;
        if (backendSuccessStreakRef.current >= 3) setBackendError((prev) => (prev ? "" : prev));
        if (response.status === 401) {
          handleUnauthorized();
          return;
        }
        if (response.status === 403 || response.status === 404) {
          localStorage.removeItem("selectedLobbyId");
          setSelectedLobbyId("");
          setCurrentLobbyName("");
          setLobbyMembers([]);
          setLobbyReadyCount(0);
          setLobbyCountdownLeft(null);
          setSelectedLobbyMode("live_locked");
          setStatus("idle");
          setNotice("Это лобби недоступно (удалено или вы не участник). Выберите лобби снова.");
          void fetchLobbies(authToken);
          return;
        }
        if (!response.ok) return;
        const json = (await response.json()) as {
          name?: string;
          status?: string;
          playback_mode?: LobbyMode;
          ready_count?: number;
          countdown_left?: number | null;
          members?: Array<{
            user_id: string;
            nickname: string;
            is_ready: boolean;
            connection_state: string;
            lobby_score?: number;
          }>;
        };
        if (typeof json.name === "string" && json.name.trim()) setCurrentLobbyName(json.name.trim());
        setStatus(json.status ?? "idle");
        setSelectedLobbyMode((json.playback_mode as LobbyMode) ?? "live_locked");
        setLobbyReadyCount(typeof json.ready_count === "number" ? json.ready_count : 0);
        setLobbyCountdownLeft(typeof json.countdown_left === "number" ? json.countdown_left : null);
        setLobbyMembers(Array.isArray(json.members) ? json.members : []);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        backendFailStreakRef.current += 1;
        backendSuccessStreakRef.current = 0;
        if (backendFailStreakRef.current >= 2) {
          setBackendError(
            `Нет связи с API (сейчас: ${API_BASE}). Проверьте в браузере ${HEALTH_URL} — должно быть {"status":"ok"}.`
          );
        }
      }
    },
    [fetchLobbies, handleUnauthorized]
  );

  const joinLobbyAction = useCallback(
    async (authToken: string, lobbyId: string) => {
      try {
        const response = await fetch(`${API_BASE}/lobbies/${encodeURIComponent(lobbyId)}/join`, {
          method: "POST",
          headers: { Authorization: `Bearer ${authToken}` },
        });
        if (!response.ok) {
          setError("Не удалось войти в лобби. Обновите список и попробуйте снова.");
          await fetchLobbies(authToken);
          return;
        }
        setSelectedLobbyId(lobbyId);
        localStorage.setItem("selectedLobbyId", lobbyId);
        await fetchLobbySnapshot(authToken, lobbyId);
      } catch {
        setBackendError(
          `Нет связи с API (сейчас: ${API_BASE}). Проверьте в браузере ${HEALTH_URL} — должно быть {"status":"ok"}.`
        );
      }
    },
    [fetchLobbies, fetchLobbySnapshot]
  );

  const createLobbyAction = useCallback(
    async (authToken: string) => {
      const name = lobbyNameDraft.trim();
      if (!name) {
        setError("Введите название лобби.");
        return;
      }
      const response = await fetch(`${API_BASE}/lobbies`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${authToken}` },
        body: JSON.stringify({
          name,
          max_players: clampLobbyMaxPlayers(lobbyMaxPlayersDraft),
          playback_mode: lobbyModeDraft,
        }),
      });
      if (!response.ok) return;
      const json = (await response.json()) as { lobby_id?: string };
      const lobbyId = (json.lobby_id ?? "").trim();
      if (!lobbyId) return;
      setSelectedLobbyId(lobbyId);
      localStorage.setItem("selectedLobbyId", lobbyId);
      await fetchLobbies(authToken);
      await fetchLobbySnapshot(authToken, lobbyId);
    },
    [fetchLobbies, fetchLobbySnapshot, lobbyMaxPlayersDraft, lobbyModeDraft, lobbyNameDraft]
  );

  const setReadyAction = useCallback(
    async (authToken: string, ready: boolean) => {
      if (!selectedLobbyId) return;
      await fetch(`${API_BASE}/lobbies/${encodeURIComponent(selectedLobbyId)}/ready`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${authToken}` },
        body: JSON.stringify({ ready }),
      });
      // Состояние приходит по WebSocket (lobby_member_updated) после background broadcast на сервере.
    },
    [selectedLobbyId]
  );

  const leaveLobbyAction = useCallback(
    async (authToken: string) => {
      if (!selectedLobbyId) return;
      try {
        await fetch(`${API_BASE}/lobbies/${encodeURIComponent(selectedLobbyId)}/leave`, {
          method: "POST",
          headers: { Authorization: `Bearer ${authToken}` },
        });
      } catch {
        // Keep UI responsive even if backend is temporarily unavailable.
      }
      localStorage.removeItem("selectedLobbyId");
      setSelectedLobbyId("");
      setCurrentLobbyName("");
      setLobbyMembers([]);
      setLobbyReadyCount(0);
      setLobbyCountdownLeft(null);
      setStatus("idle");
      void fetchLobbies(authToken);
    },
    [fetchLobbies, selectedLobbyId]
  );

  useEffect(() => {
    const storedToken = localStorage.getItem("token");
    const storedMe = localStorage.getItem("nickname");
    const storedLobbyId = localStorage.getItem("selectedLobbyId");
    if (storedToken && storedMe) {
      setToken(storedToken);
      setMe(storedMe);
      if (storedLobbyId) setSelectedLobbyId(storedLobbyId);
    }
    setIsReady(true);
  }, []);

  const loggedIn = Boolean(token);

  const canSubmit = useMemo(() => lobbyVideoUrl.length > 0 && status !== "stopped", [lobbyVideoUrl, status]);
  const sliderMaxOffsetSec = 90 * 60;
  const timelineRightSec = useMemo(() => {
    const fromPredictions = recentPredictions.reduce((mx, item) => {
      const start = parseAnswerStartSec(item.answer);
      if (start == null) return mx;
      return Math.max(mx, start + 30);
    }, 0);
    return Math.max(timelineAnchorSec + 60, Math.ceil(videoPositionSec || 0), fromPredictions);
  }, [recentPredictions, timelineAnchorSec, videoPositionSec]);

  const timelineSpanSec = Math.max(1, timelineRightSec - timelineAnchorSec);

  const disputeBySubmissionId = useMemo(() => {
    const m: Record<string, DisputeRow> = {};
    for (const d of disputes) {
      m[d.submission_id] = d;
    }
    return m;
  }, [disputes]);

  const timelineMarkers = useMemo(() => {
    return recentPredictions
      .map((item) => {
        const sec = parseAnswerStartSec(item.answer);
        if (sec == null) return null;
        let colorClass = "bg-slate-500";
        if (item.resolution_status === "hit") colorClass = "bg-emerald-400";
        else if (item.resolution_status === "miss") colorClass = "bg-amber-400";
        const left = Math.min(100, Math.max(0, ((sec - timelineAnchorSec) / timelineSpanSec) * 100));
        return { id: item.submission_id, left, colorClass, sec };
      })
      .filter((x): x is { id: string; left: number; colorClass: string; sec: number } => Boolean(x));
  }, [recentPredictions, timelineAnchorSec, timelineSpanSec]);

  const timelineMinuteTickPcts = useMemo(() => {
    const a = timelineAnchorSec;
    const L = timelineSpanSec;
    const out: number[] = [];
    const step = 60;
    const first = Math.ceil(a / step) * step;
    for (let sec = first; sec <= a + L; sec += step) {
      const pct = ((sec - a) / L) * 100;
      if (pct >= -0.01 && pct <= 100.01) out.push(Math.min(100, Math.max(0, pct)));
    }
    return out;
  }, [timelineAnchorSec, timelineSpanSec]);

  const offsetMajorTickPcts = useMemo(() => {
    const max = sliderMaxOffsetSec;
    const step = 5 * 60;
    const out: number[] = [];
    for (let s = 0; s <= max; s += step) {
      out.push((s / max) * 100);
    }
    return out;
  }, [sliderMaxOffsetSec]);

  const authSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError("");
    setNotice("");
    if (authMode === "register" && nickname.length > 15) {
      setError("Никнейм не длиннее 15 символов.");
      return;
    }
    try {
      const url = authMode === "login" ? "/auth/login" : "/auth/register";
      const response = await fetch(`${API_BASE}${url}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nickname, password }),
      });
      const json = await response.json();
      if (!response.ok) {
        throw new Error(json.detail ?? "Ошибка авторизации");
      }
      if (authMode === "register") {
        setAuthMode("login");
        setNotice("Регистрация успешна. Теперь выполните вход.");
        return;
      }
      localStorage.setItem("token", json.access_token);
      localStorage.setItem("nickname", json.user.nickname);
      setToken(json.access_token);
      setMe(json.user.nickname);
      setNotice("");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (
        err instanceof TypeError ||
        msg === "Failed to fetch" ||
        msg.toLowerCase().includes("failed to fetch") ||
        msg.toLowerCase().includes("networkerror")
      ) {
        setError(
          `Сервер недоступен (сейчас: ${API_BASE}). Проверьте ${HEALTH_URL} в браузере. Адрес API задан в src/app/page.tsx (API_BASE); backend по умолчанию — py run.py на порту 8088.`
        );
        return;
      }
      setError(msg || "Ошибка");
    }
  };

  const fetchLobbyState = async (authToken: string) => {
    if (selectedLobbyId) {
      await fetchLobbySnapshot(authToken, selectedLobbyId);
      return;
    }
    await apiGetJson<{
      status: string;
      video_url?: string;
      discipline?: string | null;
      leaderboard_top10?: LeaderboardRow[];
      active_users?: number;
    }>("/lobby/state", authToken, (json) => {
      setStatus(json.status);
      setLobbyVideoUrl(json.video_url ?? "");
      setVideoUrlDraft(json.video_url ?? "");
      lastLobbyVideoAppliedRef.current = (json.video_url ?? "").trim();
      setDiscipline(json.discipline ?? null);
      setLeaderboard(json.leaderboard_top10 ?? []);
      setActiveUsers(json.active_users ?? 0);
      if (!json.video_url) {
        setDota2HudBar({ scoreRadiant: null, scoreDire: null, gameClockSec: null });
        setKillfeedTracks([]);
        setDotaKillCounter(0);
                // dotaKillHashesRef.current = new Set();
      } else if (json.discipline !== "dota2") {
        setDota2HudBar({ scoreRadiant: null, scoreDire: null, gameClockSec: null });
        setKillfeedTracks([]);
        setDotaKillCounter(0);
                // dotaKillHashesRef.current = new Set();
      }
    });
  };

  const fetchPlaybackState = async (authToken: string) => {
    try {
      const response = await fetch(`${API_BASE}/lobby/playback-state`, {
        headers: { Authorization: `Bearer ${authToken}` },
      });
      if (response.status === 401) {
        handleUnauthorized();
        return;
      }
      if (!response.ok) return;
      const json = (await response.json()) as { position_sec?: number | null; is_playing?: boolean };
      if (typeof json.position_sec === "number" && Number.isFinite(json.position_sec) && json.position_sec >= 0) {
        setInitialPlayback({
          position_sec: json.position_sec,
          is_playing: Boolean(json.is_playing),
        });
      } else {
        setInitialPlayback(null);
      }
    } catch {
      // молча: лобби может ещё не успеть засинхронизировать позицию
    }
  };

  const fetchPredictions = async (authToken: string) => {
    await apiGetJson<{ items: Prediction[] }>("/predictions/active", authToken, (json) => {
      setPredictions(json.items ?? []);
    });
  };

  const fetchLeaderboard = async (authToken: string) => {
    await apiGetJson<{ items: LeaderboardRow[] }>("/leaderboard/top10", authToken, (json) => {
      setLeaderboard(json.items ?? []);
    });
  };

  const fetchRecentPredictions = async (authToken: string) => {
    if (recentInFlightRef.current) return;
    recentInFlightRef.current = true;
    try {
      const controller = new AbortController();
      const t = setTimeout(() => controller.abort(), 8000);
      try {
        const response = await fetch(`${API_BASE}/predictions/recent`, {
          headers: { Authorization: `Bearer ${authToken}` },
          signal: controller.signal,
        });
        backendSuccessStreakRef.current += 1;
        backendFailStreakRef.current = 0;
        if (backendSuccessStreakRef.current >= 3) setBackendError((prev) => (prev ? "" : prev));
        if (response.status === 401) {
          handleUnauthorized();
          return;
        }
        if (!response.ok) return;
        const json = (await response.json()) as { items?: RecentPrediction[] };
        setRecentPredictions(json.items ?? []);
      } finally {
        clearTimeout(t);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      backendFailStreakRef.current += 1;
      backendSuccessStreakRef.current = 0;
      if (backendFailStreakRef.current >= 2)
        setBackendError(
          `Нет связи с API (сейчас: ${API_BASE}). Проверьте в браузере ${HEALTH_URL} — должно быть {"status":"ok"}.`
        );
    } finally {
      recentInFlightRef.current = false;
    }
  };

  const fetchStreamLog = async (authToken: string) => {
    if (streamLogInFlightRef.current) return;
    streamLogInFlightRef.current = true;
    try {
      const controller = new AbortController();
      const t = setTimeout(() => controller.abort(), 8000);
      try {
        const response = await fetch(`${API_BASE}/lobby/stream-log`, {
          headers: { Authorization: `Bearer ${authToken}` },
          signal: controller.signal,
        });
        backendSuccessStreakRef.current += 1;
        backendFailStreakRef.current = 0;
        if (backendSuccessStreakRef.current >= 3) setBackendError((prev) => (prev ? "" : prev));
        if (response.status === 401) {
          handleUnauthorized();
          return;
        }
        if (!response.ok) return;
        const json = (await response.json()) as { items?: StreamLogRow[] };
        setStreamLogRows(json.items ?? []);
      } finally {
        clearTimeout(t);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      backendFailStreakRef.current += 1;
      backendSuccessStreakRef.current = 0;
      if (backendFailStreakRef.current >= 2)
        setBackendError(
          `Нет связи с API (сейчас: ${API_BASE}). Проверьте в браузере ${HEALTH_URL} — должно быть {"status":"ok"}.`
        );
    } finally {
      streamLogInFlightRef.current = false;
    }
  };

  const fetchDisputes = async (authToken: string) => {
    try {
      const response = await fetch(`${API_BASE}/disputes/recent`, {
        headers: { Authorization: `Bearer ${authToken}` },
      });
      if (response.status === 401) {
        handleUnauthorized();
        return;
      }
      if (!response.ok) return;
      const json = (await response.json()) as { items?: DisputeRow[] };
      setDisputes(json.items ?? []);
    } catch {
      // silent: shared backend error banner already handled by other polling calls
    }
  };

  const pushEvent = useCallback((entry: string) => {
    setEvents((prev) => [`${new Date().toLocaleTimeString()} — ${entry}`, ...prev].slice(0, 20));
  }, []);

  /** HTTP по событиям (token / смена лобби); без нестабильных колбэков в deps — иначе шторм запросов. */
  useEffect(() => {
    if (!token) return;
    if (!selectedLobbyId) {
      void fetchLobbies(token);
      return;
    }
    void fetchLobbySnapshot(token, selectedLobbyId);
    void fetchLobbyState(token);
    void fetchPlaybackState(token);
    void fetchPredictions(token);
    void fetchLeaderboard(token);
    void fetchRecentPredictions(token);
    void fetchStreamLog(token);
    void fetchDisputes(token);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fetch* намеренно не в deps
  }, [token, selectedLobbyId]);

  /** Редкое обновление списка лобби, пока пользователь на экране выбора (другие игроки создают лобби). */
  useEffect(() => {
    if (!token || selectedLobbyId) return;
    const id = setInterval(() => {
      void fetchLobbies(token);
    }, 5000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, selectedLobbyId]);

  useEffect(() => {
    if (!token) return;
    const id = setInterval(() => {
      void fetchRecentPredictions(token);
    }, 5000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  useEffect(() => {
    if (!token) return;
    void fetchStreamLog(token);
    const id = setInterval(() => {
      void fetchStreamLog(token);
    }, 12000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  useEffect(() => {
    if (!token) return;
    void fetchDisputes(token);
    const id = setInterval(() => {
      void fetchDisputes(token);
    }, 10000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  useEffect(() => {
    if (!token || !selectedLobbyId) return;
    const ws = new WebSocket(
      `${WS_BASE}?token=${encodeURIComponent(token)}&lobby_id=${encodeURIComponent(selectedLobbyId)}`
    );
    let pingTimer: ReturnType<typeof setInterval> | null = null;

    const stopPing = () => {
      if (pingTimer !== null) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
    };

    const sendPing = () => {
      if (ws.readyState !== WebSocket.OPEN) return;
      try {
        ws.send("ping");
      } catch {
        stopPing();
      }
    };

    ws.onopen = () => {
      stopPing();
      pingTimer = setInterval(sendPing, 10_000);
    };

    ws.onclose = (event) => {
      stopPing();
      if (event.code === 1008) {
        handleUnauthorized("Сессия истекла или доступ запрещен. Войдите снова.");
      }
    };

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.type === "lobby_state_updated") {
          setStatus(data.payload.status ?? "idle");
          setLobbyVideoUrl(data.payload.video_url ?? "");
          setVideoUrlDraft(data.payload.video_url ?? "");
          lastLobbyVideoAppliedRef.current = (data.payload.video_url ?? "").trim();
          setDiscipline(data.payload.discipline ?? null);
          if (typeof data.payload.active_users === "number") {
            setActiveUsers(data.payload.active_users);
          }
          if (!data.payload.video_url) {
            setDota2HudBar({ scoreRadiant: null, scoreDire: null, gameClockSec: null });
            setZoneFlash({});
            setRemotePlaybackMirror(null);
            remotePlaybackMirrorSeqRef.current = 0;
          }
        }
        if (data.type === "lobby_member_updated") {
          const p = data.payload as {
            name?: string;
            status?: string;
            playback_mode?: string;
            ready_count?: number;
            countdown_left?: number | null;
            members?: Array<{
              user_id: string;
              nickname: string;
              is_ready: boolean;
              connection_state: string;
              lobby_score?: number;
            }>;
          };
          if (typeof p.name === "string" && p.name.trim()) setCurrentLobbyName(p.name.trim());
          if (typeof p.status === "string") setStatus(p.status);
          if (typeof p.playback_mode === "string") setSelectedLobbyMode(p.playback_mode as LobbyMode);
          if (typeof p.ready_count === "number") setLobbyReadyCount(p.ready_count);
          if (p.countdown_left === null || typeof p.countdown_left === "number") {
            setLobbyCountdownLeft(typeof p.countdown_left === "number" ? p.countdown_left : null);
          }
          if (Array.isArray(p.members)) setLobbyMembers(p.members);
        }
        if (data.type === "countdown_tick") {
          const p = data.payload as { countdown_left?: unknown; ready_count?: unknown };
          if (typeof p.countdown_left === "number") setLobbyCountdownLeft(p.countdown_left);
          if (typeof p.ready_count === "number") setLobbyReadyCount(p.ready_count);
        }
        if (data.type === "playback_sync_broadcast") {
          const p = data.payload as {
            position_sec?: unknown;
            is_playing?: unknown;
            client_id?: unknown;
          };
          if (typeof p.client_id !== "string" || p.client_id === playbackTabClientIdRef.current) return;
          if (typeof p.position_sec !== "number" || !Number.isFinite(p.position_sec)) return;
          if (typeof p.is_playing !== "boolean") return;
          remotePlaybackMirrorSeqRef.current += 1;
          setRemotePlaybackMirror({
            seq: remotePlaybackMirrorSeqRef.current,
            position_sec: p.position_sec,
            is_playing: p.is_playing,
            source_client_id: p.client_id,
          });
        }
        if (data.type === "predictions_published") {
          setPredictions(data.payload.items ?? []);
        }
        if (data.type === "prediction_submitted") {
          void fetchRecentPredictions(token);
        }
        if (data.type === "discipline_detected") {
          setDiscipline(data.payload.discipline ?? null);
        }
        if (data.type === "discipline_detection_failed") {
          setError("Не удалось определить дисциплину. Нужен видимый HUD/табло.");
        }
        if (data.type === "lobby_limit_reached") {
          setError(`Лобби заполнено. Максимум игроков: ${data.payload.max_users}`);
        }
        if (data.type === "score_updated") {
          const nick = data.payload.nickname ?? "игрок";
          pushEvent(`Начисление: ${nick} +${data.payload.delta} (submission ${data.payload.submission_id ?? "—"})`);
          void fetchRecentPredictions(token);
          void fetchLobbySnapshot(token, selectedLobbyId);
        }
        if (data.type === "event_detected") {
          const p = data.payload as {
            event_type?: string;
            source?: string;
            description?: string;
            side?: string;
          };
          if (disciplineRef.current === "dota2") {
            if (p.event_type === "kill") {
              setDotaKillCounter((v) => v + 1);
            }
          }
        }
        if (data.type === "pipeline_hud_tick") {
          const p = data.payload as {
            discipline?: string;
            score_radiant?: unknown;
            score_dire?: unknown;
            game_clock_sec?: unknown;
            killfeed_tracks?: unknown;
            counter_regions_debug?: unknown;
            per_zone_confirm?: unknown;
          };
          if (p.discipline === "dota2") {
            const sr = typeof p.score_radiant === "number" ? p.score_radiant : null;
            const sd = typeof p.score_dire === "number" ? p.score_dire : null;
            const gc = typeof p.game_clock_sec === "number" ? p.game_clock_sec : null;
            if (sr != null && sd != null && sr >= 0 && sd >= 0) {
              setDotaKillCounter(sr + sd);
            }
            setDota2HudBar({
              scoreRadiant: sr,
              scoreDire: sd,
              gameClockSec: gc,
            });
            if (Array.isArray(p.killfeed_tracks)) {
              const tracks = p.killfeed_tracks.filter((x): x is KillfeedTrack => {
                if (!x || typeof x !== "object") return false;
                const bb = (x as { bbox?: unknown }).bbox;
                return Array.isArray(bb) && bb.length === 4;
              });
              setKillfeedTracks(tracks);
            } else {
              setKillfeedTracks([]);
            }
            if (p.per_zone_confirm && typeof p.per_zone_confirm === "object") {
              const pzc = p.per_zone_confirm as Record<string, boolean>;
              for (const [zoneKey, confirmed] of Object.entries(pzc)) {
                if (confirmed) {
                  setZoneFlash((prev) => ({ ...prev, [zoneKey]: true }));
                  if (zoneFlashTimersRef.current[zoneKey]) clearTimeout(zoneFlashTimersRef.current[zoneKey]!);
                  zoneFlashTimersRef.current[zoneKey] = setTimeout(() => {
                    setZoneFlash((prev) => ({ ...prev, [zoneKey]: false }));
                  }, 2000);
                }
              }
            }
          }
        }
        if (data.type === "leaderboard_updated") {
          setLeaderboard(data.payload.top10 ?? []);
        }
        if (data.type === "dispute_updated") {
          void fetchDisputes(token);
          void fetchRecentPredictions(token);
        }
      } catch {
        // No-op.
      }
    };

    return () => {
      stopPing();
      if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
        ws.close();
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- token/lobby only; fetch* стабильны по смыслу
  }, [handleUnauthorized, pushEvent, selectedLobbyId, token]);

  const openDispute = async (item: RecentPrediction) => {
    if (!token) return;
    const qp = new URLSearchParams();
    if (typeof item.event_time_seconds === "number") qp.set("event_video_time_seconds", String(item.event_time_seconds));
    if (typeof item.points_awarded === "number") qp.set("awarded_delta", String(item.points_awarded));
    const response = await fetch(
      `${API_BASE}/disputes/submission/${encodeURIComponent(item.submission_id)}/open?${qp.toString()}`,
      {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      }
    );
    if (response.status === 401) {
      handleUnauthorized();
      return;
    }
    if (!response.ok) {
      const errBody = (await response.json().catch(() => ({}))) as { detail?: string };
      if (errBody.detail === "dispute_already_exists") {
        setError("Это предсказание уже было оспорено.");
        void fetchRecentPredictions(token);
        void fetchDisputes(token);
      }
      return;
    }
    await fetchDisputes(token);
    void fetchRecentPredictions(token);
  };

  const chooseDisputeOutcome = async (disputeId: string, delta: 0 | 5 | 10 | 15) => {
    if (!token) return;
    const response = await fetch(`${API_BASE}/disputes/${encodeURIComponent(disputeId)}/choose?proposed_delta=${delta}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.status === 401) {
      handleUnauthorized();
      return;
    }
    if (!response.ok) return;
    await fetchDisputes(token);
    void fetchRecentPredictions(token);
  };

  const voteDisputeDecision = async (disputeId: string, decision: "confirm" | "reject") => {
    if (!token) return;
    const response = await fetch(`${API_BASE}/disputes/${encodeURIComponent(disputeId)}/vote?decision=${decision}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.status === 401) {
      handleUnauthorized();
      return;
    }
    if (!response.ok) return;
    await fetchDisputes(token);
    void fetchRecentPredictions(token);
  };

  const applyLobbyVideo = async (targetUrl: string) => {
    if (!token) return;
    const u = targetUrl.trim();
    if (!u) return;
    setError("");
    setNotice("");
    try {
      const response = await fetch(`${API_BASE}/lobby/video`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ video_url: u }),
      });
      if (response.status === 401) {
        handleUnauthorized();
        return;
      }
      const json = await response.json();
      if (!response.ok) {
        throw new Error(json.detail ?? "Не удалось установить видео");
      }
      lastLobbyVideoAppliedRef.current = u;
      setLobbyVideoUrl(u);
      setRemotePlaybackMirror(null);
      remotePlaybackMirrorSeqRef.current = 0;
      setTimelineAnchorSec(videoPositionRef.current);
      setDota2HudBar({ scoreRadiant: null, scoreDire: null, gameClockSec: null });
      setKillfeedTracks([]);
      setDotaKillCounter(0);
      setPredictionOffsetMap({});
      await fetchPredictions(token);
      await fetchStreamLog(token);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка");
    }
  };

  useEffect(() => {
    if (!token) return;
    const u = videoUrlDraft.trim();
    if (!clientVideoUrlLooksValid(u)) return;
    if (u === lastLobbyVideoAppliedRef.current) return;
    if (videoApplyTimerRef.current) clearTimeout(videoApplyTimerRef.current);
    videoApplyTimerRef.current = setTimeout(() => {
      videoApplyTimerRef.current = null;
      void applyLobbyVideo(u);
    }, 550);
    return () => {
      if (videoApplyTimerRef.current) clearTimeout(videoApplyTimerRef.current);
    };
  }, [videoUrlDraft, token]);

  const submitPrediction = async (predictionId: string) => {
    if (!token) return;
    const prediction = predictions.find((item) => item.prediction_id === predictionId);
    if (!prediction) return;

    const body: Record<string, unknown> = { prediction_id: predictionId };
    const offsetSec = predictionOffsetMap[predictionId] ?? 0;
    const etaAbs = Math.floor((videoPositionSec + offsetSec) / 30) * 30;
    body.eta_seconds = Math.max(0, etaAbs);


    const response = await fetch(`${API_BASE}/predictions/submit`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify(body),
    });
    if (response.status === 401) {
      handleUnauthorized();
      return;
    }
    const json = await response.json();
    if (!response.ok) {
      setError(json.detail ?? "Не удалось отправить предсказание");
      return;
    }
    pushEvent(`Отправлено предсказание: ${prediction.title}`);
    await fetchRecentPredictions(token);
  };

  const simulateEvent = async (predictionId: string, eventType: string) => {
    if (!token) return;
    let testTime = Math.floor(Date.now() / 1000) % 1800;
    const offsetSec = predictionOffsetMap[predictionId] ?? 0;
    testTime = Math.max(0, Math.floor(videoPositionSec + offsetSec + 7));

    const response = await fetch(`${API_BASE}/simulate/event?event_type=${eventType}&video_time_seconds=${testTime}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.status === 401) {
      handleUnauthorized();
      return;
    }
    if (!response.ok) {
      const errBody = await response.json().catch(() => ({}));
      pushEvent(`Simulate: ошибка HTTP — ${errBody.detail ?? response.status}`);
      return;
    }
    const json = (await response.json()) as {
      affected?: Array<{ nickname?: string; delta?: number; abs_error?: number | null }>;
      debug?: { pending_before?: number; resolved_count?: number; event_time_seconds?: number; hint?: string | null };
    };
    const dbg = json.debug;
    pushEvent(
      `Simulate [${eventType}]: время события ${dbg?.event_time_seconds ?? testTime} с (${formatSecondsAsMmSs(
        dbg?.event_time_seconds ?? testTime
      )}) | было pending: ${dbg?.pending_before ?? "?"}, закрыто: ${dbg?.resolved_count ?? "?"}`
    );
    if (dbg?.hint) {
      pushEvent(`Simulate: ${dbg.hint}`);
    }
    const rows = json.affected ?? [];
    if (rows.length === 0 && !dbg?.hint) {
      pushEvent("Simulate: ни одно предсказание не сопоставлено (нет pending по этому типу).");
    }
    for (const row of rows) {
      const err = row.abs_error;
      pushEvent(
        `Simulate → ${row.nickname ?? "?"}: +${row.delta ?? 0} очк.${err != null ? ` (|Δt| = ${err} с)` : ""}`
      );
    }
    await fetchRecentPredictions(token);
  };

  const logout = () => {
    clearSessionState();
  };

  if (!isReady) {
    return <main className="min-h-screen p-8">Загрузка...</main>;
  }

  if (!loggedIn) {
    return (
      <main className="min-h-screen bg-slate-950 text-slate-100 p-8 md:p-12">
        <section className="mx-auto max-w-md rounded-xl bg-slate-900 p-6 border border-slate-800">
          <h1 className="text-2xl font-semibold mb-2">AI Prediction Game</h1>
          <p className="text-sm text-slate-300 mb-4">Локальная игра: войдите, чтобы попасть в общее лобби.</p>
          <form onSubmit={authSubmit} className="space-y-3">
            <input
              className="w-full rounded bg-slate-800 border border-slate-700 px-3 py-2"
              placeholder="Никнейм"
              value={nickname}
              maxLength={authMode === "register" ? 15 : undefined}
              onChange={(e) => setNickname(e.target.value)}
            />
            <input
              className="w-full rounded bg-slate-800 border border-slate-700 px-3 py-2"
              placeholder="Пароль"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button className="w-full rounded bg-blue-600 hover:bg-blue-500 px-3 py-2" type="submit">
              {authMode === "login" ? "Войти" : "Зарегистрироваться"}
            </button>
          </form>
          <button
            className="mt-3 text-sm underline text-slate-300"
            onClick={() => setAuthMode((prev) => (prev === "login" ? "register" : "login"))}
          >
            {authMode === "login" ? "Нет аккаунта? Зарегистрироваться" : "Уже есть аккаунт? Войти"}
          </button>
          {error ? <p className="mt-3 text-sm text-amber-300">{error}</p> : null}
          {notice ? <p className="mt-3 text-sm text-emerald-300">{notice}</p> : null}
        </section>
      </main>
    );
  }

  if (!selectedLobbyId) {
    return (
      <main className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6">
        <section className="mx-auto max-w-5xl space-y-4">
          <div className="flex items-center justify-between">
            <h1 className="text-2xl font-semibold">Лобби</h1>
            <button onClick={logout} className="rounded bg-slate-700 px-3 py-1 text-sm hover:bg-slate-600">
              Выйти
            </button>
          </div>
          <div className="rounded-xl border border-slate-800 bg-slate-900 p-4 space-y-3">
            <h2 className="font-medium">Создать лобби</h2>
            <div className="grid grid-cols-1 md:grid-cols-4 gap-2 items-end">
              <div>
                <p className="mb-1 flex h-5 items-center text-xs text-slate-400">Название</p>
                <input
                  className="h-10 w-full box-border rounded border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500"
                  value={lobbyNameDraft}
                  onChange={(e) => setLobbyNameDraft(e.target.value)}
                  placeholder="Название лобби"
                />
              </div>
              <div>
                <p className="mb-1 flex h-5 items-center text-xs text-slate-300">Лимит игроков (от 2 до 10)</p>
                <input
                  className="h-10 w-full box-border rounded border border-slate-700 bg-slate-800 px-3 py-2 text-sm"
                  type="number"
                  min={2}
                  max={10}
                  value={lobbyMaxPlayersDraft}
                  onChange={(e) => {
                    const n = Number(e.target.value);
                    setLobbyMaxPlayersDraft(Number.isFinite(n) ? n : lobbyMaxPlayersDraft);
                  }}
                  onBlur={() => setLobbyMaxPlayersDraft((v) => clampLobbyMaxPlayers(v))}
                />
              </div>
              <div>
                <div className="mb-1 flex h-5 items-center gap-1.5 text-xs text-slate-300">
                  <span className="leading-none">Режим воспроизведения</span>
                  <span
                    className="relative inline-flex shrink-0"
                    onMouseEnter={onPlaybackModeHelpEnter}
                    onMouseLeave={onPlaybackModeHelpLeave}
                  >
                    <button
                      type="button"
                      className="inline-flex h-5 w-5 items-center justify-center rounded-full border border-slate-500 text-[11px] font-semibold leading-none text-slate-400 hover:bg-slate-800"
                      aria-label="Справка по режимам воспроизведения"
                      aria-expanded={playbackModeHelpOpen}
                      aria-describedby={playbackModeHelpOpen ? "playback-mode-help-tooltip" : undefined}
                      onFocus={onPlaybackModeHelpEnter}
                      onBlur={onPlaybackModeHelpLeave}
                    >
                      ?
                    </button>
                    {playbackModeHelpOpen ? (
                      <div
                        id="playback-mode-help-tooltip"
                        role="tooltip"
                        className="absolute left-0 top-full z-50 -mt-px pt-1 w-[min(18rem,calc(100vw-2rem))]"
                      >
                        <div className="rounded border border-slate-600 bg-slate-900 p-2 text-left text-xs leading-snug text-slate-200 shadow-lg whitespace-pre-line">
                          {PLAYBACK_MODE_TOOLTIP_TEXT}
                        </div>
                      </div>
                    ) : null}
                  </span>
                </div>
                <select
                  className="h-10 w-full box-border rounded border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-slate-100"
                  value={lobbyModeDraft}
                  onChange={(e) => setLobbyModeDraft(e.target.value as LobbyMode)}
                >
                  <option value="live_locked">live_locked</option>
                  <option value="video">video</option>
                </select>
              </div>
              <div>
                <p className="mb-1 flex h-5 items-center text-xs text-slate-300">Создать лобби</p>
                <button
                  className="h-10 w-full box-border rounded bg-blue-600 px-3 py-2 text-sm hover:bg-blue-500"
                  onClick={() => token && void createLobbyAction(token)}
                >
                  Создать
                </button>
              </div>
            </div>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {lobbies.map((l) => (
              <div key={l.lobby_id} className="rounded-xl border border-slate-800 bg-slate-900 p-4 space-y-2">
                <p className="font-medium">{l.name}</p>
                <p className="text-sm text-slate-300">
                  {l.players_count}/{l.max_players} | {l.status === "playing" ? "Уже играют" : "Свободно"} |{" "}
                  {l.playback_mode}
                </p>
                <button
                  disabled={!l.can_join}
                  onClick={() => token && void joinLobbyAction(token, l.lobby_id)}
                  className="rounded bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-700 px-3 py-1 text-sm"
                >
                  Войти
                </button>
              </div>
            ))}
          </div>
        </section>
      </main>
    );
  }

  return (
    <main className="min-h-screen bg-slate-950 text-slate-100 p-4 md:p-6">
      <div className="mx-auto w-full max-w-[1750px] grid grid-cols-1 xl:grid-cols-[240px_minmax(0,1fr)_340px] gap-4">
        <div className="order-2 xl:order-1 flex flex-col gap-4 h-fit">
          <aside className="rounded-xl border border-slate-800 bg-slate-900 p-4">
            <h2 className="text-lg font-medium mb-2">Top 10</h2>
            <ul className="space-y-2 text-sm">
              {leaderboard.map((row) => (
                <li key={`${row.rank}-${row.nickname}`} className="flex justify-between">
                  <span>
                    {row.rank}. {row.nickname}
                  </span>
                  <span>{row.score}</span>
                </li>
              ))}
              {leaderboard.length === 0 ? <li className="text-slate-400">Пока нет очков</li> : null}
            </ul>
          </aside>
          <aside className="rounded-xl border border-slate-800 bg-slate-900 p-4">
            <p className="text-sm font-medium mb-2">Игроки</p>
            <div className="space-y-2 text-sm">
              {lobbyMembers.map((m) => {
                const score = typeof m.lobby_score === "number" ? m.lobby_score : 0;
                const conn = String(m.connection_state ?? "").toLowerCase();
                const readyCls = m.is_ready ? "text-emerald-400" : "text-amber-400";
                const readyText = m.is_ready ? "ready" : "not ready";
                const connCls =
                  conn === "online" ? "text-emerald-400" : conn === "offline" ? "text-red-400" : "text-slate-400";
                const connText = m.connection_state || "—";
                return (
                  <div
                    key={m.user_id}
                    className="flex flex-col gap-1 rounded border border-slate-700/80 bg-slate-800/40 px-2 py-2"
                  >
                    <span className="font-medium leading-tight text-slate-100">{m.nickname}</span>
                    <span className="text-xs leading-tight text-slate-400">
                      Очки: <span className="tabular-nums text-slate-200">{score}</span>
                    </span>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs leading-tight">
                      <span className={readyCls}>{readyText}</span>
                      <span className={connCls}>{connText}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </aside>
        </div>

        <section className="order-1 xl:order-2 rounded-xl border border-slate-800 bg-slate-900 p-4">
          <header className="flex items-center justify-between mb-4">
            <div>
              <h1 className="text-xl font-semibold">{currentLobbyName || "Лобби"}</h1>
              <p className="text-sm text-slate-300">
                Игрок: <span className="font-medium">{me}</span> | Статус: {status} | Дисциплина:{" "}
                {discipline ?? "не определена"} | Игроков в лобби: {lobbyMembers.length} | Режим: {selectedLobbyMode}
              </p>
            </div>
            <button onClick={logout} className="rounded bg-slate-700 px-3 py-1 text-sm hover:bg-slate-600">
              Выйти
            </button>
          </header>

          <div className="mb-4 rounded border border-slate-700 bg-slate-800/50 p-3">
            <p className="text-sm text-slate-300">
              Готовы: {lobbyReadyCount}/{lobbyMembers.length}
              {typeof lobbyCountdownLeft === "number" ? ` | Старт через: ${lobbyCountdownLeft}с` : ""}
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              {status !== "playing" ? (
                <>
                  <button
                    className="rounded bg-emerald-600 hover:bg-emerald-500 px-3 py-1 text-sm"
                    onClick={() => token && void setReadyAction(token, true)}
                  >
                    Готов
                  </button>
                  <button
                    className="rounded bg-amber-600 hover:bg-amber-500 px-3 py-1 text-sm"
                    onClick={() => token && void setReadyAction(token, false)}
                  >
                    Не готов
                  </button>
                </>
              ) : null}
              <button
                className="rounded bg-slate-700 hover:bg-slate-600 px-3 py-1 text-sm"
                onClick={() => token && void leaveLobbyAction(token)}
              >
                Выйти из лобби
              </button>
            </div>
          </div>

          {backendError ? (
            <p className="mb-3 text-sm text-rose-200 rounded border border-rose-800/50 bg-rose-950/35 px-3 py-2">
              {backendError}
            </p>
          ) : null}

          {status === "playing" ? (
            <div className="mb-4 space-y-2">
              <p className="text-sm text-slate-300">
                Для корректной работы нужен видимый HUD/табло на видео. Поддерживаются YouTube, Rutube и локальный тестовый
                файл из папки <code className="text-slate-200">local_video</code> по URL вида{" "}
                <code className="text-slate-200">http://127.0.0.1:8088/media/video_dota2.mp4</code>. Кадры для ИИ
                снимаются с той же отметки времени, что и плеер (YouTube — API; Rutube — postMessage; локальный —{" "}
                <code className="text-slate-200">currentTime</code> HTML5 video). Валидная ссылка отправляется на сервер
                автоматически. Детекция идёт только во время воспроизведения.
              </p>
              <div className="flex gap-2">
                <input
                  className="flex-1 rounded bg-slate-800 border border-slate-700 px-3 py-2"
                  placeholder="YouTube / Rutube или http://127.0.0.1:8088/media/video_dota2.mp4"
                  value={videoUrlDraft}
                  onChange={(e) => setVideoUrlDraft(e.target.value)}
                />
              </div>
              {error ? <p className="text-sm text-amber-300">{error}</p> : null}
            </div>
          ) : null}




          {DOTA2_HUD_DEBUG_VISIBLE && lobbyVideoUrl && discipline === "dota2" ? (
            <div
              className="mb-3 flex items-center justify-between gap-4 rounded-lg border border-slate-700 bg-slate-800/60 px-6 py-3 text-slate-100"
              style={{ maxWidth: "40cm" }}
            >
              <span className="flex-1 text-center text-2xl font-semibold tabular-nums tracking-tight">
                Kills: {dotaKillCounter}
              </span>
            </div>
          ) : null}

          {status === "playing" && lobbyVideoUrl ? (
            <>
              <div
                className="relative aspect-video w-full overflow-hidden rounded border border-slate-700 mb-2"
                style={{ maxWidth: "40cm" }}
              >
                <VideoEmbedWithPlaybackSync
                  videoUrl={lobbyVideoUrl}
                  token={token}
                  apiBase={API_BASE}
                  playbackMode={selectedLobbyMode}
                  onPositionChange={handleVideoPlaybackPosition}
                  remotePlayback={remotePlaybackMirror}
                  seekToSec={initialPlayback?.position_sec ?? null}
                />
                {DOTA2_HUD_DEBUG_VISIBLE && discipline === "dota2" ? (
                  <div className="pointer-events-none absolute inset-0 z-20">
                    {DOTA2_HUD_ZONES.map((zone) => {
                      const isFlash = Boolean(zoneFlash[zone.key]);
                      return (
                        <div
                          key={zone.key}
                          className={`absolute border-2 ${zone.colorClass}`}
                          style={{
                            left: `${zone.x * 100}%`,
                            top: `${zone.y * 100}%`,
                            width: `${zone.w * 100}%`,
                            height: `${zone.h * 100}%`,
                            backgroundColor: isFlash ? "rgba(34, 197, 94, 0.5)" : "transparent",
                          }}
                        >
                          <span className="absolute -top-5 left-0 rounded bg-slate-900/85 px-1.5 py-0.5 text-[10px] text-slate-100">
                            {zone.label}
                          </span>
                        </div>
                      );
                    })}
                    {killfeedTracks.map((tr) => {
                      const x = Math.max(0, Math.min(1, tr.bbox[0] ?? 0));
                      const y = Math.max(0, Math.min(1, tr.bbox[1] ?? 0));
                      const w = Math.max(0, Math.min(1, tr.bbox[2] ?? 0));
                      const h = Math.max(0, Math.min(1, tr.bbox[3] ?? 0));
                      const isCounted = tr.emitted_once || tr.state === "emitted";
                      return (
                        <div
                          key={`kft-${tr.track_id}-${tr.hash ?? ""}`}
                          className={`absolute border-[3px] ${
                            isCounted
                              ? "border-green-400 bg-green-400/20"
                              : "border-green-300 bg-transparent"
                          }`}
                          style={{
                            left: `${x * 100}%`,
                            top: `${y * 100}%`,
                            width: `${w * 100}%`,
                            height: `${h * 100}%`,
                          }}
                        >
                          {/* Keep line overlay minimal and stable for visual verification. */}
                        </div>
                      );
                    })}
                  </div>
                ) : null}
              </div>
              <div className="mb-4" />
            </>
          ) : (
            <div className="mb-4 rounded border border-dashed border-slate-700 p-4 text-sm text-slate-300">
              {status === "playing" ? "Видео не установлено" : "Видео откроется после старта лобби"}
            </div>
          )}

          <div className="mb-4">
            <div className="space-y-2">
              {predictions.map((item) => {
                const off = predictionOffsetMap[item.prediction_id] ?? 0;
                const w0 = Math.floor((videoPositionSec + off) / 30) * 30;
                const spanL = Math.max(1, timelineSpanSec);
                const anchor = timelineAnchorSec;
                const bandLeftPct = Math.min(100, Math.max(0, ((w0 - anchor) / spanL) * 100));
                const bandWidthPct = Math.min(100 - bandLeftPct, (30 / spanL) * 100);
                const showScoreBands = bandWidthPct > 0.2;
                return (
                <div key={item.prediction_id} className="rounded border border-slate-700 p-3">
                  <p className="mb-2">{item.title}</p>
                  <div className="space-y-2">
                    <p className="text-xs font-medium text-slate-300">Шкала ответа и слайдер смещения</p>
                    <div className="relative rounded border border-slate-700 bg-slate-950/50 px-2 py-3 min-h-[3rem]">
                      {showScoreBands ? (
                        <div
                          className="pointer-events-none absolute top-1/2 z-[12] flex h-2.5 -translate-y-1/2 overflow-hidden rounded border border-slate-600/40"
                          style={{ left: `${bandLeftPct}%`, width: `${bandWidthPct}%` }}
                          title="30s window zones: blue 0-9s, green 10-20s, amber 21-30s"
                        >
                          <div className="h-full min-w-0 flex-[10] bg-sky-600/55" />
                          <div className="h-full min-w-0 flex-[11] bg-emerald-600/60" />
                          <div className="h-full min-w-0 flex-[10] bg-amber-600/55" />
                        </div>
                      ) : null}
                      <div
                        className="pointer-events-none absolute left-2 right-2 top-1/2 z-[13] flex h-3 -translate-y-1/2 flex-col justify-between"
                        aria-hidden
                      >
                        <div className="h-px w-full bg-slate-500/90" />
                        <div className="h-px w-full bg-slate-500/90" />
                      </div>
                      {timelineMinuteTickPcts.map((pct, ti) => (
                        <span
                          key={`m${ti}-${pct}`}
                          className="pointer-events-none absolute top-1/2 z-[15] h-5 w-px -translate-y-1/2 bg-slate-600/80"
                          style={{ left: `${pct}%` }}
                          aria-hidden
                        />
                      ))}
                      {timelineMarkers.map((m) => (
                        <span
                          key={m.id}
                          title={formatSecondsAsMmSs(m.sec)}
                          className={`pointer-events-none absolute z-30 top-1/2 -translate-y-1/2 h-6 w-0.5 ${m.colorClass}`}
                          style={{ left: `${m.left}%` }}
                        />
                      ))}
                      <span
                        className="pointer-events-none absolute top-1/2 z-30 h-8 w-1.5 -translate-y-1/2 rounded-sm bg-cyan-300 shadow-[0_0_14px_rgba(34,211,238,0.65)]"
                        style={{ left: `${Math.min(100, Math.max(0, ((videoPositionSec - timelineAnchorSec) / timelineSpanSec) * 100))}%` }}
                      />
                    </div>
                    <div className="rounded border border-slate-700 bg-slate-900/60 p-2 space-y-1">
                      <div className="flex justify-between text-xs text-slate-400">
                        <span>Смещение относительно текущего времени видео</span>
                        <span className="tabular-nums text-slate-300">
                          +{formatSecondsAsMmSs(predictionOffsetMap[item.prediction_id] ?? 0)}
                        </span>
                      </div>
                      <div className="relative flex h-10 items-center rounded border border-slate-600/50 bg-slate-950/40 px-2 py-1">
                        {offsetMajorTickPcts.map((pct, ti) => (
                          <span
                            key={`o${ti}`}
                            className={`pointer-events-none absolute top-1/2 z-0 h-4 -translate-y-1/2 ${
                              ti === 0 || pct < 0.02 ? "w-0.5 bg-amber-400/90" : "w-px bg-slate-600/75"
                            }`}
                            style={{ left: `${pct}%` }}
                            aria-hidden
                          />
                        ))}
                        <input
                          disabled={!canSubmit}
                          type="range"
                          min={0}
                          max={sliderMaxOffsetSec}
                          step={15}
                          value={(() => {
                            const v = predictionOffsetMap[item.prediction_id] ?? 0;
                            const stepped = Math.round(v / 15) * 15;
                            return Math.max(0, Math.min(sliderMaxOffsetSec, stepped));
                          })()}
                          onChange={(e) => {
                            const sec = Number(e.target.value);
                            setPredictionOffsetMap((prev) => ({ ...prev, [item.prediction_id]: sec }));
                          }}
                          className="prediction-offset-slider relative z-10 w-full"
                          style={
                            {
                              "--slider-pct": `${(
                                (Math.max(
                                  0,
                                  Math.min(
                                    sliderMaxOffsetSec,
                                    Math.round((predictionOffsetMap[item.prediction_id] ?? 0) / 15) * 15
                                  )
                                ) /
                                  sliderMaxOffsetSec) *
                                100
                              ).toFixed(4)}%`,
                            } as CSSProperties
                          }
                        />
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
                      <span>Сейчас на видео: {formatSecondsAsMmSs(videoPositionSec)}</span>
                      <span>
                        Окно:{" "}
                        {formatSecondsAsMmSs(
                          Math.floor((videoPositionSec + (predictionOffsetMap[item.prediction_id] ?? 0)) / 30) * 30
                        )}
                        {" – "}
                        {formatSecondsAsMmSs(
                          Math.floor((videoPositionSec + (predictionOffsetMap[item.prediction_id] ?? 0)) / 30) * 30 + 30
                        )}
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        disabled={!canSubmit}
                        onClick={() => submitPrediction(item.prediction_id)}
                        className="rounded bg-emerald-600 px-3 py-1 text-sm hover:bg-emerald-500 disabled:opacity-60"
                      >
                        Submit
                      </button>
                      <button
                        onClick={() => simulateEvent(item.prediction_id, item.event_type)}
                        className="rounded bg-purple-600 px-3 py-1 text-sm hover:bg-purple-500"
                      >
                        Simulate
                      </button>
                    </div>
                  </div>
                </div>
                );
              })}
              {predictions.length === 0 ? <p className="text-sm text-slate-300">Пока нет активных шаблонов предсказаний (установите видео с распознанной дисциплиной)</p> : null}
            </div>
          </div>

            <div className="mb-3 w-full">
              <div className="rounded border border-slate-700 bg-slate-900/50 p-3 text-xs text-slate-300 space-y-2">
                <h2 className="text-lg font-medium mb-1 text-slate-100">Правила</h2>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div>
                    <p className="text-slate-200 font-medium mb-1">Как работает окно ответа (30 секунд)</p>
                    <ul className="space-y-1 list-disc pl-5">
                      <li>Окно всегда длиной 30 с и привязано к шагу 30 с на шкале.</li>
                      <li>Зона <span className="text-sky-300">0-9 с</span>: до 5 очков (если не сработала зона 10-20 с).</li>
                      <li>Зона <span className="text-emerald-300">10-20 с</span>: сразу 15 очков.</li>
                      <li>Зона <span className="text-amber-300">21-30 с</span>: 5 очков.</li>
                      <li>После окончания окна: 0 очков.</li>
                    </ul>
                  </div>
                  <div className="md:border-l md:border-slate-700 md:pl-3">
                    <p className="mb-1 text-slate-200 font-medium">Маркеры на таймлайне</p>
                    <ul className="space-y-1">
                      <li className="flex items-center gap-2">
                        <span className="text-emerald-300">Зелёный - попадание</span>
                        <span className="inline-block h-4 w-0.5 bg-emerald-400" aria-hidden />
                      </li>
                      <li className="flex items-center gap-2">
                        <span className="text-amber-300">Оранжевый - промах</span>
                        <span className="inline-block h-4 w-0.5 bg-amber-400" aria-hidden />
                      </li>
                      <li className="flex items-center gap-2">
                        <span className="text-slate-300">Серый - ожидание</span>
                        <span className="inline-block h-4 w-0.5 bg-slate-500" aria-hidden />
                      </li>
                    </ul>
                  </div>
                </div>
              </div>

            </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div>
              <h2 className="text-lg font-medium mb-2">Лог действий</h2>
              <p className="text-xs text-slate-500 mb-1">Ваши нажатия, ответ сервера на Simulate и начисления.</p>
              <ul className="space-y-1 text-sm text-slate-300 max-h-48 overflow-y-auto pr-1">
                {events.map((item, idx) => (
                  <li key={`${item}-${idx}`}>{item}</li>
                ))}
              </ul>
            </div>
            <div>
              <h2 className="text-lg font-medium mb-2">Лог видеопотока</h2>
              <p className="text-xs text-slate-500 mb-1">
                Журнал с сервера (обновляется ~каждые 2.5 с): запуск пайплайна, определение дисциплины, события потока и
                ошибки Ollama. Не теряется при обновлении страницы, пока живёт процесс бэкенда.
              </p>
              <ul className="space-y-1 text-sm text-slate-300 max-h-48 overflow-y-auto pr-1">
                {streamLogRows.length === 0 ? (
                  <li className="text-slate-500">Пока пусто — установите видео или проверьте, что бэкенд и Ollama доступны.</li>
                ) : (
                  streamLogRows.map((row) => (
                    <li key={row.seq}>
                      {new Date(row.at).toLocaleTimeString()} — {row.line}
                    </li>
                  ))
                )}
              </ul>
            </div>
          </div>
        </section>

        <aside className="order-3 xl:order-3 rounded-xl border border-slate-800 bg-slate-900 p-4 h-fit">
          <div className="rounded border border-slate-700 bg-slate-900/50 p-3 mb-4">
                <h3 className="text-base font-medium mb-2 text-slate-100">Оспаривание событий</h3>
                <p className="text-xs text-slate-400 mb-2">
                  Инициатор выбирает новый исход (0 / +5 / +10 / +15), остальные игроки подтверждают или опровергают.
                </p>
                <div className="space-y-2 max-h-56 overflow-y-auto pr-1">
                  {disputes.map((d) => (
                    <article key={d.dispute_id} className="rounded border border-slate-700 bg-slate-950/45 p-2 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <p className="text-slate-200 font-medium truncate">{d.nickname}: {d.prediction_title}</p>
                        <span className={`text-[11px] px-1.5 py-0.5 rounded border ${
                          d.status === "confirmed"
                            ? "border-emerald-600 text-emerald-300"
                            : d.status === "rejected"
                              ? "border-rose-700 text-rose-300"
                              : "border-amber-700 text-amber-300"
                        }`}>
                          {d.status === "confirmed" ? "Подтверждено" : d.status === "rejected" ? "Отклонено" : d.status === "voting" ? "Голосование" : "Открыто"}
                        </span>
                      </div>
                      <p className="mt-1 text-slate-300">
                        Время события: {typeof d.event_video_time_seconds === "number" ? formatSecondsAsMmSs(d.event_video_time_seconds) : "—"}
                      </p>
                      <p className="mt-1 text-slate-300">
                        Исход системы: {d.awarded_delta > 0 ? `+${d.awarded_delta}` : d.awarded_delta} | Предложено: {typeof d.proposed_delta === "number" ? (d.proposed_delta > 0 ? `+${d.proposed_delta}` : d.proposed_delta) : "не выбрано"}
                      </p>

                      {d.status === "open" && d.is_initiator ? (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {[0, 5, 10, 15].map((v) => (
                            <button
                              key={`${d.dispute_id}-${v}`}
                              type="button"
                              onClick={() => void chooseDisputeOutcome(d.dispute_id, v as 0 | 5 | 10 | 15)}
                              className="rounded border border-slate-600 bg-slate-800 px-2 py-1 text-xs text-slate-100 hover:bg-slate-700"
                            >
                              {v === 0 ? "0" : `+${v}`}
                            </button>
                          ))}
                        </div>
                      ) : null}

                      {d.status === "voting" && !d.is_initiator ? (
                        <div className="mt-2 flex flex-wrap gap-2">
                          <button
                            type="button"
                            disabled={d.my_vote === "confirm"}
                            onClick={() => void voteDisputeDecision(d.dispute_id, "confirm")}
                            className="rounded border border-emerald-700 bg-emerald-900/40 px-2 py-1 text-xs text-emerald-200 hover:bg-emerald-800/50 disabled:opacity-50"
                          >
                            Подтвердить
                          </button>
                          <button
                            type="button"
                            disabled={d.my_vote === "reject"}
                            onClick={() => void voteDisputeDecision(d.dispute_id, "reject")}
                            className="rounded border border-rose-700 bg-rose-900/35 px-2 py-1 text-xs text-rose-200 hover:bg-rose-800/45 disabled:opacity-50"
                          >
                            Опровергнуть
                          </button>
                        </div>
                      ) : null}

                      <p className="mt-2 text-slate-400">Голоса: подтвердить {d.confirm_votes}/{d.required_votes}, опровергнуть {d.reject_votes}/{d.required_votes}</p>
                    </article>
                  ))}
                  {disputes.length === 0 ? <p className="text-xs text-slate-500">Пока нет оспариваемых событий.</p> : null}
                </div>
              </div>

          <div className="mt-4 border-t border-slate-800 pt-3">
            <h3 className="text-base font-medium mb-2">Предсказания игроков</h3>
            <div className="space-y-2 overflow-y-auto pr-1" style={{ maxHeight: "20cm" }}>
              {recentPredictions.map((item) => {
                const hit = typeof item.points_awarded === "number" && item.points_awarded > 0;
                const resolved = item.resolution_status === "hit" || item.resolution_status === "miss";
                const disputeStatus = item.dispute_status ?? disputeBySubmissionId[item.submission_id]?.status;
                const disputed = Boolean(disputeStatus);
                const cardClass = disputed
                  ? "rounded border border-amber-600/85 bg-amber-950/40 p-2 text-sm transition-colors"
                  : hit
                    ? "rounded border border-emerald-700/80 bg-emerald-950/35 p-2 text-sm transition-colors"
                    : "rounded border border-slate-700 bg-slate-900/80 p-2 text-sm transition-colors";
                return (
                  <article key={item.submission_id} className={cardClass}>
                    <p className="font-medium">{item.nickname}</p>
                    <p className="text-slate-300">{item.prediction_title}</p>
                    {disputed ? (
                      <p className="mt-1 text-xs font-medium text-amber-200">{disputeStatusLabel(disputeStatus)}</p>
                    ) : null}
                    <div className="mt-1 grid grid-cols-[1fr_auto] gap-x-2 gap-y-0.5 items-baseline text-xs sm:text-sm">
                      <span className={disputed ? "text-amber-100/90" : "text-emerald-200/90"}>
                        Ответ: {item.answer}
                      </span>
                      <span className="text-right text-slate-400 tabular-nums">
                        {resolved ? (
                          item.points_awarded != null ? (
                            <span
                              className={
                                hit
                                  ? disputed
                                    ? "text-amber-300 font-medium"
                                    : "text-emerald-300 font-medium"
                                  : "text-slate-500"
                              }
                            >
                              Очки: {item.points_awarded > 0 ? `+${item.points_awarded}` : item.points_awarded}
                            </span>
                          ) : (
                            "Очки: —"
                          )
                        ) : (
                          <span className="text-slate-500">Ожидает</span>
                        )}
                      </span>
                    </div>
                    {resolved && !disputed ? (
                      <div className="mt-2">
                        <button
                          type="button"
                          onClick={() => void openDispute(item)}
                          className="rounded border border-slate-600 bg-slate-800 px-2 py-1 text-xs text-slate-100 hover:bg-slate-700"
                        >
                          Оспорить
                        </button>
                      </div>
                    ) : null}
                  </article>
                );
              })}
              {recentPredictions.length === 0 ? (
                <p className="text-sm text-slate-400">Пока нет отправленных предсказаний</p>
              ) : null}
            </div>
          </div>
        </aside>
      </div>
    </main>
  );
}

function disputeStatusLabel(status: string | undefined): string {
  switch (status) {
    case "confirmed":
      return "Оспорено — спор подтверждён";
    case "rejected":
      return "Оспорено — спор отклонён";
    case "open":
      return "Оспорено — спор открыт";
    case "voting":
      return "Оспорено — идёт голосование";
    default:
      return "Оспорено";
  }
}

function formatSecondsAsMmSs(total: number): string {
  if (!Number.isFinite(total) || total < 0) {
    return "?:??";
  }
  const m = Math.floor(total / 60);
  const s = Math.floor(total % 60);
  return `${m}:${s.toString().padStart(2, "0")}`;
}



function parseAnswerStartSec(answer: string | null | undefined): number | null {
  if (!answer) return null;
  const m = answer.match(/(\d{2}):(\d{2})/);
  if (!m) return null;
  const mm = Number(m[1]);
  const ss = Number(m[2]);
  if (!Number.isFinite(mm) || !Number.isFinite(ss) || ss < 0 || ss >= 60) return null;
  return mm * 60 + ss;
}
