import type {
  SessionSettings, SessionSnapshot, SessionSummary, SettingsView, Strictness, Tab,
} from "./types";

/** Decided by index.html's first script (the stored choice, else the system's) before anything
 *  painted; the same rule again here, so a page that script did not reach still gets its theme. */
export let theme: "light" | "dark" =
  (document.documentElement.dataset.theme ??
    localStorage.getItem("supervisor-theme") ??
    (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark"
    ? "dark"
    : "light";
export function setTheme(value: "light" | "dark"): void {
  theme = value;
}

export const draft = {
  goal: "",
  mode: "timer" as "timer" | "pomodoro",
  rhythm: 0,
  rounds: 4,
  duration_minutes: 25,
  strictness: "normal" as Strictness,
  voiceId: "starter-female",
};

export let activeTab: Tab = "session";
export function setActiveTab(value: Tab): void {
  activeTab = value;
}
export let settingsView: SettingsView = "home";
export function setSettingsView(value: SettingsView): void {
  settingsView = value;
}
export let snapshot: SessionSnapshot | null = null;
/** A snapshot carries the settings; taking one in takes both. */
export function setSnapshot(value: SessionSnapshot): void {
  snapshot = value;
  settings = value.settings;
}
export let settings: SessionSettings = {
  default_strictness: "normal",
  voice_profile: "Starter voice",
  status_window_enabled: true,
  status_window_on_top: true,
  webcam_gpu: false,
  webcam_enabled: false,
  webcam_camera: 0,
};
export function setSettings(value: SessionSettings): void {
  settings = value;
}
export let history: SessionSummary[] = [];
export function setHistory(value: SessionSummary[]): void {
  history = value;
}
export const knownHistoryIds = new Set<number>();
export let siteNames: Record<string, string> = {};
export function setSiteNames(value: Record<string, string>): void {
  siteNames = value;
}
export let appNames: Record<string, string> = {};
export function setAppNames(value: Record<string, string>): void {
  appNames = value;
}
/** What a site or app is called: the name the user gave it (tried as typed, then in lower case,
 *  the way rules match), else `fallback`, its own label. */
export function displayName(kind: string, key: string, fallback: string): string {
  const names = kind === "website" ? siteNames : appNames;
  return names[key] ?? names[key.toLowerCase()] ?? fallback;
}
export let lastError = "";
export function setLastError(value: string): void {
  lastError = value;
  noteProblem(value);
}
/** The last error a page's notice said, for Report a problem: kept after the notice is gone. */
export let lastProblem = "";
export function noteProblem(value: string): void {
  lastProblem = value || lastProblem;
}

/** What each read that runs beside others last failed with. */
const readErrors: Record<string, string> = {};
/** A read started ("") or failed. It takes back or replaces only its own error: another step's
 *  stays until that is tried again or left. */
export function setReadError(read: "trends" | "periods" | "week", value: string): void {
  if (!lastError || lastError === readErrors[read]) {
    setLastError(value);
  }
  readErrors[read] = value;
}

/** An error banner is about the step that failed; leaving the tab or closing a pop-up moves
 *  on from it. Removed in place, since a pop-up closing repaints only its own layer. */
export function clearLastError(): void {
  lastError = "";
  document.getElementById("last-error")?.remove();
}

/** The id of the session most recently seen running, so its end can find its own summary. */
export let lastSessionId = 0;
export function setLastSessionId(value: number): void {
  lastSessionId = value;
}
