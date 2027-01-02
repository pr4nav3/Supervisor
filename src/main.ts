import "./styles.css";
import { invoke } from "@tauri-apps/api/core";
import { emit, listen } from "@tauri-apps/api/event";
import type {
  AppRule, CurrentSession, NudgeVoice, PhraseLibraryState, SessionSnapshot,
  SessionSummary, StorageNotice, Strictness, Tab, WebcamFrame,
} from "./core/types";
import { dayKey } from "./core/format";
import { afterPointer, app, appView, composing, errorText, escapeHtml, showFeedback, showProblem } from "./core/dom";
import {
  activeTab, clearLastError, draft, history, knownHistoryIds, lastError, setActiveTab, setAppNames,
  setHistory, setLastError, setLastSessionId, setSiteNames,
  setSnapshot, setTheme, settings, settingsView, snapshot, theme,
} from "./core/state";
import {
  captureUiState, focusNewDialog, invokeSnapshot, reconcilePolling, refreshHistory, refreshSnapshot, restoreUiState,
  wire,
} from "./core/shell";
import { EYE_SVG } from "./core/cards";
import { flippedStats } from "./screens/report";
import { refreshTrends, trends, trendsAction } from "./screens/trends";
import {
  applyWebcamFrame, cameraDown, paintWebcamDom, setWebcamCamera, setWebcamEnabled, setWebcamGpu,
  webcamAction,
} from "./screens/webcam";
import {
  distractionDismissedFor, distractionIsActive, distractionLatchKey, overlayAction, overlayMayDraw,
  overlayMoreOpen, overlayPlacement, overlayVoiceArrived, renderOverlay, setQuitAsked, syncOverlayPlacement, windowWanted,
} from "./screens/overlay";
import {
  closeFirstRun, currentFirstRunStep, discardPractice, FIRST_RUN_KEY, firstRunAction, firstRunOpen,
  onboardingVisible, paintFirstRunLive, practice, PRACTICE_KEY, practiceIds, refreshCaptureAccess,
  renderFirstRun, setFirstRunOpen, setFirstRunStep, setPractice, setPracticeQuietUntil,
} from "./screens/firstRun";
import {
  handleRuleAction, paintRuleEditorHost, ruleEditor, ruleEditorInput, saveRuleForm, setPermanentRules,
  setRuleEditor, setRuleNames,
} from "./screens/rules";
import { bindPreflight, preflightAction, preflightOpen } from "./screens/preflight";
import {
  leaveSettingsPage, offerAppUpdate, renderSettings, settingsAction, updateDefaultStrictness, updateStatusWindowEnabled,
} from "./screens/settings";
import {
  bindClipsControls, bindPhraseEditor, clipQueue, linesAction, newToneDraft, phraseBank, phraseEditor,
  setCustomPhrases, setCustomPhraseSets, setHiddenPhrases, setLinesUnread, setPhraseOverrides,
  toneDeleteArmed, toneMenuOpen, toneRename,
} from "./screens/lines";
import {
  announceNudge, bindVoicePreview, bindVoiceWaveforms, dismissDownloadModal, ensureSelectedVoice,
  fitVoiceCardNames, fitVoiceRow, modelDeleteOpen, normalizeStoredVoiceId, nudgeAudio, paintPlayingClip, recordedVoice,
  recordingOpen, refreshVoiceDownload, refreshVoiceStatus, renderVoiceDialogs, stopClip, voiceAction,
  voiceBusy, voiceDeleteTargetId, voiceDialog, voiceDownload, voiceError, voiceInfoId,
} from "./screens/voice";
import {
  animateOnArrival, appEdit, appEditTitle, arriveAtWeek, closeWeekPicker, fitShareStats, historyAction,
  historyConfirm, historySearch, historyView, historyWeek, historyWeekStart, noteNewHistory,
  openHistoryReport, paintModalLayer, paintWeekPicker, refreshHistoryWeek, renderHistory, renderModalLayer,
  saveAppEdit, scheduleHistorySearch, sessionReport, setHistorySearch, shareOpen, weekPickerOpen, weekRecap,
} from "./screens/history";
import {
  bindSessionReview, breakOverLine, forgetLiveReport, liveTimer, paintSoFar, playMoment, playNudge, playSessionOver,
  quitConfirmOpen, renderSession, sessionAction, sessionOver, sessionReview, sessionRulesOpen,
  setQuitConfirmOpen, setSessionOver, setSessionRulesOpen, stateLook, statusChip,
} from "./screens/session";
import { dayCardKey, fitQuote, homeAction, homeTip, renderStreakChip } from "./screens/home";

wire({ applySnapshot, bindEvents, editorIsOpen, refreshSnapshotNow, render, runAction });

window.addEventListener("storage", (event) => {
  if (event.key !== "supervisor-theme") {
    return;
  }
  setTheme(event.newValue === "dark" ? "dark" : "light");
  document.documentElement.dataset.theme = theme;
  windowPainted();
});
window.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeTopLayer();
  }
});
// Loading the page again is a browser's: it loses what was typed. Its menu (Back, Refresh, Print)
// comes only where it has Copy and Paste.
if (!import.meta.env?.DEV) {
  window.addEventListener("keydown", (event) => {
    // By the key's number, as Windows does: on a Russian keyboard R types another letter.
    const r = event.keyCode === 82 && (event.ctrlKey || event.metaKey) && !event.altKey;
    if (r || event.key === "F5" || event.key === "BrowserRefresh") {
      event.preventDefault();
    }
  }, true);
  window.addEventListener("contextmenu", (event) => {
    const { clientX: x, clientY: y } = event;
    const selected = getSelection();
    const onSelected = selected?.type === "Range" && [...selected.getRangeAt(0).getClientRects()]
      .some((line) => x >= line.left && x <= line.right && y >= line.top && y <= line.bottom);
    if (!onSelected && !(event.target as Element).matches("textarea, input:not([type=range], [type=checkbox], [type=radio])")) {
      event.preventDefault();
    }
  });
}
// A file let go on the page would open in its place, and the app would be gone until a restart.
// Only text and links are taken, and only by a text field.
for (const type of ["dragover", "drop"] as const) {
  window.addEventListener(type, (event) => {
    const { dataTransfer } = event;
    if (dataTransfer && !dataTransfer.types.includes("Files") && (event.target as Element).matches(":read-write")) {
      return;
    }
    event.preventDefault();
    if (dataTransfer) {
      dataTransfer.dropEffect = "none";
    }
  });
}
// A hidden page's timers run as seldom as once a minute; back in view, it catches up at once.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    void refreshSnapshotNow();
  }
});
let historyHydrated = false;
let paintedViewKey = "";

/** What couldn't be read at launch, as the banner names it. */
const unread: string[] = [];
/** Those of them that were damaged: set aside, so a restart goes on without them (json_setting in storage.rs). */
const damaged: string[] = [];

/** Takes one launch read in. One that failed leaves the others alone. */
function take<T>(read: PromiseSettledResult<T>, what: string, set: (value: T) => void): void {
  if (read.status === "fulfilled") {
    set(read.value);
  } else {
    console.error(read.reason);
    (String(read.reason).startsWith("Something Supervisor had saved was damaged") ? damaged : unread).push(what);
  }
}

function setPhraseLibrary(library: PhraseLibraryState): void {
  setCustomPhraseSets(library.custom_tones);
  setHiddenPhrases(new Set(library.hidden_phrases));
  // An edited line whose bundled original is gone (the old break-over set) stays the user's.
  const bundled = new Set(phraseBank.map((phrase) => phrase.id));
  setCustomPhrases([
    ...library.custom_phrases,
    ...library.phrase_overrides.filter((phrase) => !bundled.has(phrase.id)),
  ]);
  setPhraseOverrides(Object.fromEntries(
    library.phrase_overrides.filter((phrase) => bundled.has(phrase.id)).map((phrase) => [phrase.id, phrase]),
  ));
}

/** The main window's own startup reads: history, rules, lines and names, and the practice or first run
 *  left over from last time. Settings come with the first snapshot. */
async function loadMainState(): Promise<void> {
  const [loadedHistory, loadedRules, loadedRuleNames, loadedLibrary, loadedSiteNames, loadedAppNames] = await Promise.allSettled([
    invoke<SessionSummary[]>("get_history"),
    invoke<AppRule[]>("get_rules"),
    invoke<Record<string, string>>("get_rule_names"),
    invoke<PhraseLibraryState>("get_phrase_library"),
    invoke<Record<string, string>>("get_site_names"),
    invoke<Record<string, string>>("get_app_names"),
  ]);
  take(loadedHistory, "your past sessions", setHistory);
  take(loadedRules, "your distractions", setPermanentRules);
  // Only the chips read these; without them each rule shows under its own name.
  take(loadedRuleNames, "your names for distractions", setRuleNames);
  take(loadedLibrary, "your lines", setPhraseLibrary);
  setLinesUnread(loadedLibrary.status === "rejected");
  take(loadedSiteNames, "your names for websites", setSiteNames);
  take(loadedAppNames, "your names for apps", setAppNames);
  // Every past session is known, except the newest one no report was ever offered for: a
  // session ended by quitting, or finished while the window was away, is offered on launch.
  const offered = Number(localStorage.getItem("review.lastOffered") ?? "0");
  history.forEach((item, index) => {
    if (index > 0 || item.id <= offered) {
      knownHistoryIds.add(item.id);
    }
  });
  void refreshCaptureAccess();
  // Coming back from System Settings is when a permission changes.
  window.addEventListener("focus", () => {
    void refreshCaptureAccess();
    // Idle, nothing polls: a window left open overnight still shows yesterday.
    afterPointer(() => {
      if (!editorIsOpen() && !typingInField() && viewKey() !== paintedViewKey) {
        render();
      }
    });
  });
  // A practice the app closed on: never offered as a report, ended and removed now.
  const stalePractice = Number(localStorage.getItem(PRACTICE_KEY) ?? "0");
  if (stalePractice) {
    practiceIds.add(stalePractice);
    knownHistoryIds.add(stalePractice);
    void (async () => {
      try {
        const now = await invoke<SessionSnapshot>("get_session_snapshot");
        if (now.current?.id === stalePractice) {
          setPracticeQuietUntil(Date.now() + 5000);
          await invoke("stop_session");
        }
      } catch {
        // Removed below either way.
      }
      await discardPractice(stalePractice);
    })();
  }
  // The first launch opens the first run; after that it waits on Home's Getting started line. With
  // history off there are no sessions either, but the lines can't be read, so that is not one.
  const read = [loadedHistory, loadedLibrary].every(({ status }) => status === "fulfilled");
  if (read && history.length === 0 && localStorage.getItem(FIRST_RUN_KEY) !== "1") {
    setFirstRunOpen(true);
  }
}

async function init(): Promise<void> {
  render();
  // The timer window reads nothing of its own: each snapshot brings its settings, and what the
  // window in front is called now.
  if (appView === "main") {
    await loadMainState().catch(showFailure);
    await listen<WebcamFrame>("webcam-frame", (event) => {
      applyWebcamFrame(event.payload);
    });
    // A rule added elsewhere (the timer window's Add to distractions) must reach this copy.
    // Only this window writes chip names, so they are not re-read here: a read that landed before
    // this window's own save finished would show a renamed chip under its old name.
    await listen("rules-changed", async () => {
      setPermanentRules(await invoke<AppRule[]>("get_rules"));
      render();
    });
    // The daily check found and installed a new worker build.
    await listen("voice-engine-updated", async () => {
      await refreshVoiceStatus(false);
      showFeedback("Voice engine updated", 3000);
    });
    // The daily check found a newer Supervisor; installing waits for the Settings button.
    await listen<string>("app-update-available", (event) => offerAppUpdate(event.payload));
    // The backend sends this once per nudge, the moment it is due (a webview timer would be
    // throttled while the window is minimized).
    await listen("session-nudge", async () => {
      // Past the poll's in-flight guard: the line must come from the snapshot with this nudge.
      await refreshSnapshotNow();
      void playNudge(snapshot?.current ?? null);
      paintFirstRunLive(snapshot?.current ?? null);
    });
    // These read the fresh snapshot, so they skip the poll's in-flight guard.
    await listen<string>("session-moment", async (event) => {
      await refreshSnapshotNow();
      void playMoment(event.payload);
    });
    // Sent once when a session ends, whether it ran out or was ended early. Mute means silence:
    // only the report opens.
    await listen<boolean>("session-end", async ({ payload: muted }) => {
      await refreshSnapshotNow();
      if (!muted) {
        void playSessionOver();
      }
    });
    // Sessions that ended while nothing could be saved are saved now, and no poll sees it: Home
    // and History count them. Their end is minutes ago, so no report opens by itself.
    await listen<number[]>("session-saved-late", async ({ payload: ids }) => {
      ids.forEach((id) => knownHistoryIds.add(id));
      localStorage.setItem("review.lastOffered", String(Math.max(Number(localStorage.getItem("review.lastOffered") ?? "0"), ...ids)));
      await refreshHistory();
      await Promise.all([refreshTrends(), refreshHistoryWeek(false)]);
      await refreshSnapshotNow();
    });
    // Quit (the tray, the Dock, the main window's X or Cmd-Q) with a session running: ask first.
    await listen("quit-requested", () => {
      setQuitConfirmOpen(true);
      paintModalLayer();
    });
    // A page loaded again lost the question, and the timer window still holds its cards for it.
    void emit("quit-question", quitConfirmOpen);
    // The timer window holds its cards back for the question, but not while it is left open behind
    // another window.
    for (const [name, inFront] of [["focus", true], ["blur", false]] as const) {
      window.addEventListener(name, () => {
        if (quitConfirmOpen) {
          void emit("quit-question", inFront);
        }
      });
    }
    // The card's orb: stop the line, or hear it again.
    await listen<string>("nudge-control", (event) => {
      if (!nudgeAudio) {
        return;
      }
      if (event.payload === "stop") {
        nudgeAudio.pause();
      } else {
        stopClip();
        nudgeAudio.currentTime = 0;
        void nudgeAudio.play().then(() => announceNudge(true)).catch(() => announceNudge(false));
      }
    });
  }
  if (appView === "overlay") {
    // A card due while this window is hidden: its own 1 s timer is throttled, the push is not.
    // Idle, this window doesn't poll: a session starting is a push too.
    for (const name of ["session-nudge", "session-moment"]) {
      await listen(name, () => refreshSnapshotNow());
    }
    // It can come before this page has seen that the last session ended, or the timer turned off.
    await listen<boolean>("session-start", ({ payload: began }) => {
      windowWanted(began);
      paintedViewKey = "";
      return refreshSnapshotNow();
    });
    await listen<NudgeVoice>("nudge-voice", (event) => overlayVoiceArrived(event.payload));
    await listen("quit-requested", () => setQuitAsked(true));
    await listen<boolean>("quit-question", (event) => setQuitAsked(event.payload));
  }
  await refreshSnapshot();
  historyHydrated = true;
  if (appView === "overlay") {
    windowPainted();
  }

  if (appView === "main") {
    // With history off, the storage notice already says why.
    if (unread.length + damaged.length && snapshot?.storage_notice?.kind !== "off") {
      const list = (items: string[]) => new Intl.ListFormat("en").format(items);
      setLastError([
        unread.length ? `Supervisor couldn't read ${list(unread)}. Restart it to try again.` : "",
        damaged.length ? `Damaged and set aside: ${list(damaged)}. Supervisor starts without them next time.` : "",
      ].filter(Boolean).join(" "));
    }
    // One rebuild once the focus days and the voice list are both in, so the calendar is drawn
    // with its data. That is the first frame worth showing.
    void Promise.all([refreshTrends(), refreshVoiceStatus(false)]).catch(showFailure).then(() => {
      render();
      showOnceOnScreen();
    });
    // Not waited for: History's week, read ahead so arriving there draws it at once.
    void refreshHistoryWeek(false);
    void refreshVoiceDownload();
  }
}

/** Gives the window the theme's colour, which shows wherever the page hasn't drawn yet (a window
 *  growing), and shows the main window the first time. */
function windowPainted(): void {
  void invoke("window_painted", { dark: theme === "dark" }).catch(() => {});
}

/** The main window starts out of sight, so launch never shows an empty frame: it is shown once
 *  the frame just drawn is on the screen. Animation frames can't tell when that is (out of sight
 *  they run ahead of the frames reaching the screen), so the brand heading, new in every render,
 *  carries `elementtiming`: its entry comes once the frame it is in has been presented. Without
 *  element timing (WebKit), the next animation frame, or a moment later: out of sight there may
 *  be none. */
function showOnceOnScreen(): void {
  if (!PerformanceObserver.supportedEntryTypes.includes("element")) {
    requestAnimationFrame(windowPainted);
    setTimeout(windowPainted, 50);
    return;
  }
  new PerformanceObserver((list, observer) => {
    // A heading a later render replaced is no longer connected; its frame is out of date.
    const entries = list.getEntries() as (PerformanceEntry & { element: Element | null })[];
    if (entries.some((entry) => entry.element?.isConnected)) {
      observer.disconnect();
      windowPainted();
    }
  }).observe({ type: "element" });
}

/** Takes a snapshot in, from the poll or from a command's reply. A session that just ended
 *  opens its report and review once, from whichever arrives first; while a dialog or editor is
 *  open it stays pending and opens when the next snapshot finds the way clear. True when the
 *  report is opening (the caller draws nothing). */
export async function applySnapshot(next: SessionSnapshot): Promise<boolean> {
  // A session ending adds to History: read it before taking in the snapshot that shows the end.
  if (appView === "main" && snapshot?.current && snapshot.current.id !== next.current?.id) {
    await refreshHistory();
    // And History's week, so the next arrival there draws it with the session at once.
    void refreshHistoryWeek(false);
  }
  // The first snapshot brings the saved settings: the start screen begins from them.
  if (appView === "main" && !snapshot) {
    draft.voiceId = normalizeStoredVoiceId(next.settings.voice_profile);
  }
  // SQLite can hand a deleted id (the practice's) to a new session, whose report must still open.
  if (next.current && snapshot && next.current.id !== snapshot.current?.id) {
    knownHistoryIds.delete(next.current.id);
    practiceIds.delete(next.current.id);
    forgetLiveReport();
  }
  const wasUnsaved = snapshot?.current?.id === 0;
  setSnapshot(next);
  if (next.current) {
    setLastSessionId(next.current.id);
  }
  if (!next.current && sessionRulesOpen) {
    setSessionRulesOpen(false);
    setRuleEditor(null);
  }
  // The session ended on its own while Quit was asking: there is nothing left to end.
  if (!next.current) {
    setQuitConfirmOpen(false);
  }
  // The practice ended: End practice, its reminder answered, End session, or it ran out. Once it
  // caught something, on to the last step.
  if (practice && next.current?.id !== practice.id) {
    const run = practice;
    setPractice(null);
    setPracticeQuietUntil(Date.now() + 5000);
    if (run.caught) {
      setFirstRunStep("done");
      localStorage.setItem(FIRST_RUN_KEY, "1");
    }
    void discardPractice(run.id);
  }
  const newest = noteNewHistory(history);
  if (!newest || !historyHydrated) {
    return false;
  }
  if (practiceIds.has(newest)) {
    knownHistoryIds.add(newest);
    return false;
  }
  if (appView !== "main" || next.current) {
    // The status window never shows reports; a new session already running has moved on.
    knownHistoryIds.add(newest);
    return false;
  }
  // Nothing could be saved when it started, so it ran as 0; it has its row now.
  if (wasUnsaved) {
    setLastSessionId(newest);
  }
  // Not while a dialog or editor is open: a recording or clip job would vanish behind History.
  if (!editorIsOpen()) {
    void openHistoryReport(newest, true);
    return true;
  }
  return false;
}

/** What the last snapshot read failed with, "" once one worked. */
let pollError = "";

export async function refreshSnapshotNow(): Promise<void> {
  try {
    const next = await invoke<SessionSnapshot>("get_session_snapshot");
    if (await applySnapshot(next)) {
      return;
    }
    if (appView === "main") {
      ensureSelectedVoice();
    }
    historyHydrated = true;
    // Only the poll's own error goes: another stays until its step is tried again or left. The
    // timer window shows an error once, as a toast; cleared here, the same one can show again.
    if (lastError === pollError || appView === "overlay") {
      setLastError("");
    }
    pollError = "";
  } catch (error) {
    pollError = errorText(error);
    setLastError(pollError);
  }

  afterPointer(drawReading);
  reconcilePolling();
}

function drawReading(): void {
  if (appView === "main" && activeTab === "settings" && settingsView === "webcam") {
    return;
  }
  // While something is being edited or typed into, only paint in place. The rebuild
  // waits for the next tick after the editor closes or the field loses focus.
  if (editorIsOpen() || typingInField() || viewKey() === paintedViewKey) {
    paintLive(snapshot?.current ?? null);
  } else {
    render();
  }
}

/** Escape closes what is on top, by the action of its own button where that does the same. */
function closeTopLayer(): void {
  clearLastError();
  const inHistory = activeTab === "history";
  const layers: [open: unknown, close: string | (() => void)][] = [
    // Quit can be chosen from the tray over anything, so its question is on top (renderModalLayer).
    [quitConfirmOpen, "cancel-quit"],
    [voiceBusy === "download-model" && ["complete", "cancelling", "error"].includes(voiceDownload?.phase ?? ""), dismissDownloadModal],
    // Its button opens the report as well.
    [sessionOver, () => {
      setSessionOver(null);
      paintModalLayer();
    }],
    [shareOpen, "close-share"],
    // The delete confirm sits over the engine popup: it closes first.
    [modelDeleteOpen, "cancel-delete-model"],
    [voiceDialog, `close-${voiceDialog}`],
    [newToneDraft !== null, "cancel-new-tone"],
    [toneMenuOpen || toneRename || toneDeleteArmed, "cancel-delete-tone"],
    // A voice job under way: what is below stays.
    [voiceBusy, () => {}],
    [appEdit, "app-edit-cancel"],
    [ruleEditor, () => {
      setRuleEditor(null);
      paintRuleEditorHost();
    }],
    [phraseEditor, "cancel-phrase-editor"],
    [historyConfirm, "cancel-history-confirm"],
    [voiceDeleteTargetId, "cancel-delete-voice"],
    [voiceInfoId, "close-voice-info"],
    [recordingOpen, "close-recording"],
    [sessionRulesOpen, "close-session-rules"],
    // Escape skips the first run, but never walks out on a practice that is running.
    [firstRunOpen, () => practice || closeFirstRun()],
    [preflightOpen, "close-preflight"],
    // Both are kept for when History is opened again: Escape on another tab isn't about them.
    [inHistory && sessionReview, "review-later"],
    [inHistory && (historyView === "report" || historyView === "trends"), "close-report"],
    [weekPickerOpen, "toggle-week-picker"],
    [inHistory && historySearch, clearHistorySearch],
    [overlayMoreOpen, "toggle-overlay-more"],
    // The distraction card: Escape is Back to my task.
    [appView === "overlay" && distractionIsActive(), "dismiss-distraction"],
    [appView === "main" && activeTab === "settings" && settingsView !== "home", "back-settings"],
  ];
  const close = layers.find(([open]) => open)?.[1];
  if (typeof close === "string") {
    void runAction(close);
  } else {
    close?.();
  }
}

function clearHistorySearch(): void {
  setHistorySearch("");
  const input = document.querySelector<HTMLInputElement>("#history-search");
  if (input) {
    input.value = "";
  }
  scheduleHistorySearch();
}

export function editorIsOpen(): boolean {
  return (
    firstRunOpen ||
    preflightOpen ||
    sessionRulesOpen ||
    ruleEditor !== null ||
    appEdit !== null ||
    shareOpen ||
    phraseEditor !== null ||
    newToneDraft !== null ||
    toneRename !== null ||
    recordingOpen ||
    historyConfirm !== null ||
    quitConfirmOpen ||
    voiceDeleteTargetId !== null ||
    voiceInfoId !== null ||
    clipQueue?.phase === "working" ||
    voiceDialog !== null ||
    modelDeleteOpen ||
    voiceBusy !== null
  );
}

/** A focused text field or dropdown in the main window; a rebuild would drop the caret or close the list. */
function typingInField(): boolean {
  const el = document.activeElement;
  if (appView !== "main" || !el || !app.contains(el)) {
    return false;
  }
  if (el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) {
    return true;
  }
  return el instanceof HTMLInputElement && !["checkbox", "radio", "range", "button"].includes(el.type);
}

function sessionViewKey(current: CurrentSession | null): string {
  if (!current) {
    return "";
  }
  const focus = current.focus;
  const rules = current.exceptions.map((rule) => `${rule.target}\t${rule.value}`).join("\n");
  return [
    current.id,
    current.status,
    current.goal,
    current.duration_seconds,
    current.strictness,
    current.snoozed_until_seconds ?? "",
    focus?.state ?? "",
    current.supervisor_in_front ? 1 : 0,
    current.unreadable_browser ?? "",
    focus?.distracting ? 1 : 0,
    focus?.interrupt ? 1 : 0,
    focus?.matched_rule?.value ?? "",
    focus?.activity.key ?? "",
    current.metrics.nudges,
    current.camera.phone ? 1 : 0,
    current.camera.phone_distracted ? 1 : 0,
    current.pomodoro ? `${current.pomodoro.round}:${current.pomodoro.phase}` : "",
    rules,
  ].join("\u001f");
}

function viewKey(): string {
  const current = snapshot?.current ?? null;
  return [
    appView,
    // Home's date, note and calendar turn over at midnight.
    dayKey(new Date()),
    activeTab,
    settingsView,
    historyView,
    weekRecap?.start ?? "",
    // Other tabs show the session only in the status chip (painted in place), so a focus
    // change doesn't rebuild History or Settings.
    appView === "overlay" || activeTab === "session" ? sessionViewKey(current) : "",
    current && cameraDown(current) ? 1 : 0,
    settings.status_window_on_top ? 1 : 0,
    settings.status_window_enabled ? 1 : 0,
    draft.voiceId,
    voiceInfoId ?? "",
    overlayPlacement,
    distractionLatchKey,
    distractionDismissedFor,
    lastError,
    voiceError,
    history.length,
    // Home's Getting started line and tips follow history, permissions and settings.
    `${onboardingVisible()}${homeTip()?.id ?? ""}${firstRunOpen ? currentFirstRunStep() : ""}${practice ? `${practice.id}${practice.caught}` : ""}`,
    historyWeekStart,
    historyWeek?.sessions.length ?? "",
    sessionReport?.id ?? "",
    dayCardKey,
    trends.daily_focus.length,
    snapshot?.storage_notice?.kind ?? "",
  ].join("\u001f");
}

/** The parts of a live session that change between rebuilds, painted in place. */
function paintLive(current: CurrentSession | null): void {
  if (!current) {
    return;
  }
  paintFirstRunLive(current);
  const chip = document.querySelector<HTMLElement>(".status-chip");
  if (chip) {
    chip.textContent = statusChip(current);
  }
  const slab = document.querySelector<HTMLElement>(".active-state-card");
  if (slab) {
    const { title, colour } = stateLook(current);
    slab.className = `state-slab active-state-card ${colour}`;
    const headline = slab.querySelector("h2");
    if (headline) {
      headline.textContent = title;
    }
  }
  const { label, percent } = liveTimer(current);
  document.querySelectorAll<HTMLElement>(".active-timer strong, .interrupt-time").forEach((node) => {
    node.textContent = label;
  });
  const overlayTime = document.querySelector<HTMLElement>(".overlay-progress > span");
  if (overlayTime) {
    overlayTime.textContent = `${label} left`;
  }
  const breakOver = document.querySelector<HTMLElement>(".moment-break-over .moment-goal");
  if (breakOver && current.pomodoro?.phase === "break_over") {
    breakOver.textContent = breakOverLine(current.pomodoro);
  }
  paintSoFar(current);
  document
    .querySelectorAll<HTMLElement>(".overlay-progress .progress > span")
    .forEach((node) => {
      node.style.width = `${percent}%`;
    });
}

/** The timer window's last error already shown as a toast. */
let toastedError = "";

export function render(): void {
  const current = snapshot?.current ?? null;
  const ui = captureUiState();
  if (appView === "overlay") {
    const page = renderOverlay(current);
    if (!overlayMayDraw()) {
      return;
    }
    app.innerHTML = page;
    bindEvents();
    syncOverlayPlacement();
    restoreUiState(ui);
    // This window has no banner: an error shows once as a toast.
    if (lastError !== toastedError) {
      toastedError = lastError;
      if (lastError) {
        showProblem(lastError);
      }
    }
    paintedViewKey = viewKey();
    reconcilePolling();
    return;
  }

  // With history off, the storage notice says why nothing can be read from it.
  const error = snapshot?.storage_notice?.kind === "off" && lastError.startsWith("History is off") ? "" : lastError;
  // The eye outlives the redraw: a new one would drop its blink and the way it was looking.
  const eye = document.querySelector(".brand-eye");
  app.innerHTML = `
    <div class="app-shell">
      <header class="topbar">
        <div>
          <h1 class="brand" elementtiming="brand">${EYE_SVG}Supervisor</h1>
        </div>
        <div class="topbar-status">
          ${current ? `<button class="status-chip" type="button" data-tab="session">${escapeHtml(statusChip(current))}</button>` : renderStreakChip()}
          <button class="theme-toggle" type="button" data-action="toggle-theme" aria-pressed="${theme === "dark"}">${theme === "dark" ? "Dark" : "Light"}</button>
        </div>
      </header>

      <nav class="tabs" aria-label="Supervisor sections">
        ${tabButton("session", "Session")}
        ${tabButton("settings", "Settings")}
        ${tabButton("history", "History")}
      </nav>

      ${error ? `<section class="notice" id="last-error" role="alert">${escapeHtml(error)}</section>` : ""}
      ${renderStorageNotice(snapshot?.storage_notice ?? null)}
      ${voiceError && activeTab === "settings" ? `<section class="notice">${escapeHtml(voiceError)}</section>` : ""}

      ${activeTab === "session" ? renderSession(current) : ""}
      ${activeTab === "settings" ? renderSettings() : ""}
      ${activeTab === "history" ? renderHistory() : ""}
      <div id="first-run-layer" class="slot">${renderFirstRun()}</div>
      <div id="voice-layer">${renderVoiceDialogs()}</div>
      <div id="modal-layer" class="slot">${renderModalLayer()}</div>
    </div>
  `;

  if (eye) {
    document.querySelector(".brand-eye")?.replaceWith(eye);
  }
  bindEvents();
  aimEye();
  fitVoiceCardNames();
  fitQuote();
  fitShareStats();
  if (document.fonts.status !== "loaded") {
    void document.fonts.ready.then(() => {
      fitVoiceCardNames();
      // The webfont changes the other cards' heights, and so the room the quote has.
      fitQuote();
      fitShareStats();
    });
  }
  restoreUiState(ui);
  focusNewDialog();
  if (activeTab === "settings" && settingsView === "webcam") {
    paintWebcamDom();
  }
  if (current) {
    paintSoFar(current);
  }
  paintedViewKey = viewKey();
  reconcilePolling();
}

const KEPT_SESSIONS = {
  all: "Your past sessions were kept, though some may be missing their timeline.",
  some: "Some past sessions couldn't be read. The others were kept, though some may be missing their timeline.",
  none: "Past sessions could not be kept.",
};

/** History storage trouble, in plain sentences, with what it means for this session. */
function renderStorageNotice(notice: StorageNotice | null): string {
  if (!notice) {
    return "";
  }
  const text =
    notice.kind === "reset"
      ? `Supervisor's history file was damaged, so it started a fresh one. ${KEPT_SESSIONS[notice.sessions]} ${notice.kept ? "Your settings, rules, lines and personalities were kept." : "Your settings, rules, lines and personalities could not be recovered."} The old file is kept at ${notice.moved_to}.`
      : notice.kind === "off"
        ? `History isn't being saved right now because ${notice.reason}. Sessions still run, but on the starter settings and distractions, and nothing is kept.`
        : `Saving to history failed because ${notice.reason}. The timer keeps running, but this session may be missing from History.`;
  return `<section class="notice notice-storage"><span>${escapeHtml(text)}</span><button class="small-button" type="button" data-action="dismiss-storage-notice">Dismiss</button></section>`;
}
window.addEventListener("resize", () =>
  requestAnimationFrame(() => {
    fitShareStats();
    fitQuote();
    fitVoiceRow();
  }),
);

/** Where the pointer last was, so the header's eye looks there, as the site's does. */
let pointer: { x: number; y: number } | null = null;
let eyeFrame = 0;
window.addEventListener(
  "pointermove",
  (event) => {
    pointer = { x: event.clientX, y: event.clientY };
    eyeFrame ||= requestAnimationFrame(() => {
      eyeFrame = 0;
      aimEye();
    });
  },
  { passive: true },
);

/** A click on the eye blinks it, as the site's does; the timed blink starts over after it. */
let winkTimer = 0;
document.addEventListener("click", (event) => {
  const eye = (event.target as Element | null)?.closest?.(".brand-eye");
  if (!eye) {
    return;
  }
  eye.classList.remove("wink");
  void eye.getBoundingClientRect();
  eye.classList.add("wink");
  clearTimeout(winkTimer);
  winkTimer = window.setTimeout(() => eye.classList.remove("wink"), 400);
});

/** Turns the eye toward the pointer, up to the site's 18/128 of its width. */
function aimEye(): void {
  const eye = document.querySelector<SVGSVGElement>(".brand-eye");
  const look = eye?.querySelector<SVGGElement>(".look");
  const box = eye?.getBoundingClientRect();
  if (!look || !box || !pointer || !box.width) {
    return;
  }
  const dx = pointer.x - (box.left + box.width / 2);
  const dy = pointer.y - (box.top + box.height / 2);
  const distance = Math.hypot(dx, dy) || 1;
  const reach = (Math.min(distance / 40, 1) * 18) / 128;
  look.style.transform = `translate(${(dx / distance) * reach}px, ${(dy / distance) * reach}px)`;
}

// The buttons of every screen, wired once per window: a redraw's markup needs no binding. A button
// inside an action card (a voice card) runs only its own action. Role=button cards take Enter and
// Space like a button.
document.addEventListener("click", (event) => {
  const target = event.target as Element;
  const tab = target.closest<HTMLElement>("[data-tab]");
  const next = tab?.dataset.tab as Tab | undefined;
  if (next && next !== activeTab) {
    clearLastError();
    animateOnArrival(next);
    setActiveTab(next);
    if (next !== "settings") {
      leaveSettingsPage();
      setRuleEditor(null);
    }
    closeWeekPicker();
    // A report or Trends left open draws from what it showed; the week is read again.
    if (next === "history" && historyView === "list") {
      void arriveAtWeek().catch(showFailure);
    } else {
      render();
    }
  }
  const button = target.closest<HTMLElement>("[data-action]");
  if (button && button.getAttribute("aria-disabled") !== "true") {
    void runAction(button.dataset.action || "", button);
  }
  const rule = target.closest<HTMLButtonElement>("[data-rule-action]");
  if (rule) {
    void handleRuleAction(rule).catch(showFailure);
  }
  const flip = target.closest<HTMLButtonElement>("[data-stat-flip]");
  if (flip) {
    const key = flip.dataset.statFlip ?? "";
    const flipped = !flippedStats.has(key);
    if (flipped) {
      flippedStats.add(key);
    } else {
      flippedStats.delete(key);
    }
    flip.classList.toggle("is-flipped", flipped);
    flip.setAttribute("aria-pressed", String(flipped));
  }
});
document.addEventListener("keydown", (event) => {
  const card = event.target as HTMLElement;
  if (card.matches?.("[data-action]:not(button)") && (event.key === "Enter" || event.key === " ")) {
    event.preventDefault();
    card.click();
  }
});
// The distraction form's boxes, wherever it shows: its Website and App rows are redrawn while
// the name is typed, so they are listened to here, not bound per redraw.
document.addEventListener("input", (event) => {
  const input = event.target as HTMLInputElement;
  if (input.closest?.(".rule-editor")) {
    ruleEditorInput(input);
  }
});
document.addEventListener("click", (event) => {
  if (!weekPickerOpen) {
    return;
  }
  const target = event.target as Element | null;
  if (target?.closest(".week-picker, .history-week-label")) {
    return;
  }
  closeWeekPicker();
  paintWeekPicker();
});

/** Every listener for the markup inside `root`: the whole document after a full rebuild, or one
 *  slot after paintSlot, so a partial redraw is wired exactly like a full one. */
export function bindEvents(root: ParentNode = document): void {
  // The closing line's pop-up also goes away on a click outside it, but not on the second half of
  // the double click on End session that brought it up.
  root.querySelector(".session-over-backdrop")?.addEventListener("click", (event) => {
    if (event.target === event.currentTarget && (event as MouseEvent).detail < 2) {
      clearLastError();
      setSessionOver(null);
      paintModalLayer();
    }
  });
  root.querySelectorAll<HTMLFormElement>("[data-rule-form]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void saveRuleForm();
    });
  });

  const searchInput = root.querySelector("#history-search") as HTMLInputElement | null;
  searchInput?.addEventListener("input", () => {
    setHistorySearch(searchInput.value);
    scheduleHistorySearch();
  });
  // The app popup's fields: the title follows the name as it is typed; Enter saves.
  root.querySelectorAll<HTMLInputElement>("#app-edit-name, #app-edit-address").forEach((input) => {
    input.addEventListener("input", () => {
      if (!appEdit) {
        return;
      }
      if (input.id === "app-edit-name") {
        appEdit.name = input.value;
      } else {
        appEdit.address = input.value;
      }
      appEdit.error = "";
      const title = document.getElementById("app-edit-title");
      if (title) {
        title.textContent = appEditTitle(appEdit);
      }
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !composing(event)) {
        event.preventDefault();
        void saveAppEdit();
      }
    });
  });

  bindPhraseEditor(root);

  root.querySelector("#overlay-snooze")?.addEventListener("change", (event) => {
    const mute = (event.target as HTMLInputElement).checked;
    void invokeSnapshot(mute ? "snooze_session" : "resume_session");
  });

  bindPreflight(root);
  bindClipsControls(root);
  bindSessionReview(root);
  // The chart on the Trends door: a click in a gap between its bars is a miss, not the door.
  root.querySelectorAll<HTMLElement>(".trend-door .trend-spark").forEach((chart) => {
    chart.addEventListener("click", (event) => {
      if (!(event.target as Element).closest("button")) {
        event.stopPropagation();
      }
    });
  });
  root.querySelector("#default-strictness")?.addEventListener("change", (event) => {
    void updateDefaultStrictness((event.target as HTMLSelectElement).value as Strictness);
  });

  root.querySelector("#status-window-enabled")?.addEventListener("change", (event) => {
    void updateStatusWindowEnabled((event.target as HTMLInputElement).checked);
  });

  root.querySelectorAll<HTMLInputElement>("#webcam-phone-use, #first-run-webcam").forEach((box) => {
    box.addEventListener("change", () => void setWebcamEnabled(box.checked));
  });

  root.querySelector("#webcam-gpu")?.addEventListener("change", (event) => {
    void setWebcamGpu((event.target as HTMLInputElement).checked);
  });

  root.querySelector("#webcam-camera")?.addEventListener("change", (event) => {
    void setWebcamCamera(Number((event.target as HTMLSelectElement).value));
  });

  root.querySelector("#voice-name")?.addEventListener("input", (event) => {
    if (recordedVoice) {
      recordedVoice.name = (event.target as HTMLInputElement).value;
      const canSave = Boolean(recordedVoice.bytes && recordedVoice.name.trim() && voiceBusy === null);
      document.querySelector<HTMLButtonElement>('[data-action="save-recorded-voice"]')?.toggleAttribute("disabled", !canSave);
    }
  });

  // The preview transport lives in the voice dialogs; another slot's paint leaves it playing.
  if (root === document || (root as Element).id === "voice-layer") {
    bindVoicePreview();
  }
  bindVoiceWaveforms(root);
  paintPlayingClip(root);
}

export async function runAction(action: string, source?: HTMLElement): Promise<void> {
  if (action === "toggle-theme") {
    setTheme(theme === "dark" ? "light" : "dark");
    localStorage.setItem("supervisor-theme", theme);
    document.documentElement.dataset.theme = theme;
    windowPainted();
    // Waves are drawn in the theme's ink; the drawn key includes the theme, so they redraw.
    bindVoiceWaveforms();
    // The share cards are drawn in the theme's colours too.
    if (shareOpen) {
      paintModalLayer();
    }
    const button = document.querySelector(".theme-toggle");
    if (button) {
      button.textContent = theme === "dark" ? "Dark" : "Light";
      button.setAttribute("aria-pressed", String(theme === "dark"));
    }
    return;
  }

  if (action === "dismiss-storage-notice") {
    await invokeSnapshot("dismiss_storage_notice");
    return;
  }

  // Each action name belongs to one screen. Every screen is asked without waiting between them,
  // so the one that has it starts exactly as it did when all the branches were one chain.
  await Promise.all([
    trendsAction(action, source),
    webcamAction(action),
    overlayAction(action),
    firstRunAction(action),
    preflightAction(action, source),
    settingsAction(action),
    linesAction(action, source),
    voiceAction(action, source),
    historyAction(action, source),
    sessionAction(action, source),
    homeAction(action, source),
  ]).catch(showFailure);
}

/** A handler that threw: the error banner says so (a toast in the timer window). */
function showFailure(error: unknown): void {
  console.error(error);
  setLastError(errorText(error));
  render();
}

function tabButton(tab: Tab, text: string): string {
  const active = activeTab === tab;
  return `<button data-tab="${tab}" class="${active ? "active" : ""}" ${active ? 'aria-current="page"' : ""} type="button">${text}</button>`;
}

void init();
