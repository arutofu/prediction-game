const STORAGE_KEY = "ai-game-playback-client-id";

/** Stable per browser tab id for playback-sync + mirror (ignore own WS echoes). */
export function getOrCreatePlaybackClientId(): string {
  if (typeof window === "undefined") return "";
  const existing = window.sessionStorage.getItem(STORAGE_KEY);
  if (existing) return existing;
  const generated = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  window.sessionStorage.setItem(STORAGE_KEY, generated);
  return generated;
}
