// The main window's own life, on main.ts itself: a session ending, the first run's practice,
// midnight. The page and the backend are stand-ins (load-screens.mjs).
import { mock, test } from "node:test";
import { setTimeout as wait } from "node:timers/promises";
import assert from "node:assert/strict";
import { backend } from "./load-screens.mjs";

const settings = { default_strictness: "normal", voice_profile: "none", status_window_enabled: true, status_window_on_top: true, webcam_gpu: false, webcam_enabled: false, webcam_camera: 0 };
const running = (id) => ({
  id, goal: "Read", status: "active", strictness: "normal", elapsed_seconds: 5, duration_seconds: 900, remaining_seconds: 895, snoozed_until_seconds: null,
  exceptions: [], focus: null, camera: { phone: false, phone_distracted: false }, pomodoro: null, metrics: { focused_seconds: 5, nudges: 0 },
});
const past = (id) => ({ id, goal: "Read", started_at: "2026-12-21T10:00:00Z", duration_seconds: 5, focus_seconds: 5, nudges: 0, top_hints: [], segments: [] });
/** What the backend holds: the running session's id, or none, and the finished ones. */
const held = { current: null, history: [past(1)] };
const snapshotNow = () => ({ current: held.current && running(held.current), settings, storage_notice: null });
Object.assign(backend, {
  get_session_snapshot: snapshotNow,
  stop_session: () => {
    held.history = [past(held.current), ...held.history];
    held.current = null;
    return snapshotNow();
  },
  delete_session: ({ id }) => {
    held.history = held.history.filter((item) => item.id !== id);
  },
  get_history: () => held.history,
  get_rules: () => [],
  get_rule_names: () => ({}),
  get_site_names: () => ({}),
  get_app_names: () => ({}),
  get_phrase_library: () => ({ custom_tones: [], hidden_phrases: [], custom_phrases: [], phrase_overrides: [] }),
  get_trends: () => ({ weeks: [], has_earlier: false, daily_focus: [] }),
  get_history_week: ({ weekStart }) => ({ week_start: weekStart, oldest_day: weekStart, sessions: held.history }),
  get_week_recap: ({ start }) => ({ start, focus_seconds: 0, session_count: 0, buckets: [], longest_stretch_seconds: 0, recovery_median_seconds: null, apps: [] }),
  get_session_report: ({ id }) => ({
    ...past(id), strictness: "normal", focus_percent: 100, focused_seconds: 5, nudge_count: 0, phone_seconds: 0, longest_stretch_seconds: 5, spans: [], events: [], apps: [],
  }),
  review_candidates: () => [],
  "plugin:event|listen": () => 0,
  window_painted: () => { asksToShow += 1; },
});
let asksToShow = 0;
// Only the newest session no report was offered for opens one at launch.
globalThis.localStorage.getItem = (key) => (key === "review.lastOffered" ? "1" : null);

/** The window's own key listeners, so a test can press Escape. */
const keydown = [];
globalThis.addEventListener = (type, listener) => type === "keydown" && keydown.push(listener);

// The window starts out of sight, where WebKit runs no animation frames.
const { requestAnimationFrame } = globalThis;
globalThis.requestAnimationFrame = () => 0;
const main = await import("../src/main.ts");
const history = await import("../src/screens/history.ts");
const firstRun = await import("../src/screens/firstRun.ts");
const shell = await import("../src/core/shell.ts");
const state = await import("../src/core/state.ts");
const settle = () => new Promise((done) => setImmediate(() => setImmediate(done)));
await settle();
await main.refreshSnapshotNow();
await settle();

test("without element timing or animation frames, the main window still asks to be shown soon", async () => {
  await wait(300); // the page's own timers are stand-ins that don't keep the test alive
  globalThis.requestAnimationFrame = requestAnimationFrame;
  assert.ok(asksToShow > 0);
});

/** Runs session `id` for a poll, then ends it. */
async function runSession(id) {
  held.current = id;
  await main.refreshSnapshotNow();
  backend.stop_session();
}

test("the first session after the practice opens its report, though it has the practice's id", async () => {
  await runSession(2);
  firstRun.practiceIds.add(2);
  await main.refreshSnapshotNow();
  await firstRun.discardPractice(2);
  await settle();
  assert.equal(history.sessionReport, null, "the practice itself gets no report");
  await runSession(2);
  await main.refreshSnapshotNow();
  await settle();
  assert.equal(history.sessionReport?.id, 2);
});

test("a session that ends while a dialog is open opens its report once the dialog closes", async () => {
  // On History too, where the pending report used to be dropped.
  mock.timers.enable({ apis: ["setInterval"] });
  try {
    state.setActiveTab("history");
    history.setSessionReport(null);
    await runSession(3);
    history.setHistoryConfirm({ kind: "delete-session", id: 1 });
    await main.refreshSnapshotNow();
    await settle();
    assert.equal(history.sessionReport, null, "not over the dialog");
    history.setHistoryConfirm(null);
    for (let second = 0; second < 2; second += 1) {
      mock.timers.tick(1000);
      await settle();
    }
    assert.equal(history.sessionReport?.id, 3);
  } finally {
    mock.timers.reset();
  }
});

test("Home is drawn again when the day turns over", async () => {
  mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 20, 23, 59) });
  try {
    state.setActiveTab("session");
    const { app: page } = await import("../src/core/dom.ts");
    main.render();
    await main.refreshSnapshotNow();
    page.innerHTML = "as drawn";
    await main.refreshSnapshotNow();
    assert.equal(page.innerHTML, "as drawn");
    mock.timers.setTime(new Date(2026, 11, 21, 0, 1).getTime());
    await main.refreshSnapshotNow();
    assert.notEqual(page.innerHTML, "as drawn");
  } finally {
    mock.timers.reset();
  }
});

test("an error stays up through the poll, which clears only its own", async () => {
  held.current = 4;
  await main.refreshSnapshotNow();
  state.setLastError("The timer could not be paused.");
  await main.refreshSnapshotNow();
  assert.equal(state.lastError, "The timer could not be paused.");
  state.clearLastError();
  backend.get_session_snapshot = () => {
    throw "The session could not be read.";
  };
  await main.refreshSnapshotNow();
  assert.equal(state.lastError, "The session could not be read.");
  backend.get_session_snapshot = snapshotNow;
  await main.refreshSnapshotNow();
  assert.equal(state.lastError, "");
  held.current = null;
});

test("Escape asks before it throws away a finished recording", async () => {
  const voice = await import("../src/screens/voice.ts");
  globalThis.Audio = class extends EventTarget {
    pause() {}
    removeAttribute() {}
  };
  let cleared = 0;
  backend.get_voice_backend_status = () => ({ model: { installed: true }, runtime: { installed: true }, system: { has_enough_ram: true }, profiles: [] });
  await voice.refreshVoiceStatus(false);
  backend.start_voice_recording = () => ({ phase: "recorded", path: "recordings/1.wav", bytes: 9, duration_seconds: 20, elapsed_seconds: 20, message: "" });
  backend.clear_voice_recording = () => ((cleared += 1), { phase: "idle" });
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  const escape = async () => {
    keydown.forEach((listener) => listener({ key: "Escape" }));
    await settle();
  };
  const asking = () => voice.renderVoiceDialogs().includes('data-action="discard-recording"');
  // Nothing recorded: Escape closes the dialog.
  await voice.voiceAction("record-voice");
  assert.equal(voice.recordingOpen, true);
  await escape();
  assert.deepEqual([voice.recordingOpen, asking()], [false, false]);

  await voice.voiceAction("record-voice");
  await voice.voiceAction("start-recording");
  voice.recordedVoice.name = "Nan";
  cleared = 0;
  await escape();
  assert.deepEqual([voice.recordingOpen, asking(), voice.recordedVoice?.name, cleared], [true, true, "Nan", 0]);
  // Escape on the question keeps it, as on every other one.
  await escape();
  assert.deepEqual([voice.recordingOpen, asking(), voice.recordedVoice?.name, cleared], [true, false, "Nan", 0]);
  // Close asks the same.
  await voice.voiceAction("close-recording");
  assert.deepEqual([voice.recordingOpen, asking(), cleared], [true, true, 0]);
  await escape();
  await escape();
  await voice.voiceAction("discard-recording");
  assert.deepEqual([voice.recordingOpen, voice.recordedVoice, cleared], [false, null, 1]);
});
