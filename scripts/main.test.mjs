// The main window's own life, on main.ts itself: a session ending, the first run's practice,
// midnight. The page and the backend are stand-ins (load-screens.mjs).
import { readFileSync } from "node:fs";
import { mock, test } from "node:test";
import { setTimeout as wait } from "node:timers/promises";
import assert from "node:assert/strict";
import { backend, toast } from "./load-screens.mjs";

const settings = { default_strictness: "normal", voice_profile: "none", status_window_enabled: true, status_window_on_top: true, webcam_gpu: false, webcam_enabled: false, webcam_camera: 0 };
const running = (id) => ({
  id, goal: "Read", status: "active", strictness: "normal", elapsed_seconds: 5, duration_seconds: 900, remaining_seconds: 895, snoozed_until_seconds: null,
  exceptions: [], focus: null, camera: { phone: false, phone_distracted: false }, pomodoro: null, metrics: { focused_seconds: 5, nudges: 0 },
});
const past = (id) => ({ id, goal: "Read", started_at: "2026-12-21T10:00:00Z", duration_seconds: 5, focus_seconds: 5, nudges: 0, top_hints: [], segments: [] });
/** What the backend holds: the running session's id, or none, and the finished ones. */
const held = { current: null, history: [past(1)] };
const snapshotNow = () => ({ current: held.current && running(held.current), settings, storage_notice: null });
/** What the backend can tell the window, by name. */
const handlers = [], pushes = {};
/** What the window told the others. */
const sent = [];
globalThis.__TAURI_INTERNALS__.transformCallback = (handler) => handlers.push(handler) - 1;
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
  stop_webcam_preview: () => null,
  list_cameras: () => [],
  "plugin:event|listen": ({ event, handler }) => {
    pushes[event] ??= handlers[handler];
    return 0;
  },
  "plugin:event|emit": ({ event, payload }) => void sent.push([event, payload]),
  window_painted: () => { asksToShow += 1; },
});
let asksToShow = 0;
// Only the newest session no report was offered for opens one at launch.
globalThis.localStorage.getItem = (key) => (key === "review.lastOffered" ? "1" : null);

/** The window's own key listeners, so a test can press Escape. */
const keydown = [];
/** Everything the window listens for, by name, so a test can press and release. */
const heard = {};
globalThis.addEventListener = (type, listener, first) => {
  (heard[type] ??= []).push(listener);
  if (type === "keydown" && !first) keydown.push(listener);
};

/** The page's own click listeners, so a test can click a tab. */
const clicked = [];
document.addEventListener = (type, listener) => type === "click" && clicked.push(listener);

// The window starts out of sight, where WebKit runs no animation frames.
const { requestAnimationFrame } = globalThis;
globalThis.requestAnimationFrame = () => 0;
const main = await import("../src/main.ts");
const { dayKey } = await import("../src/core/format.ts");
const history = await import("../src/screens/history.ts");
const firstRun = await import("../src/screens/firstRun.ts");
const shell = await import("../src/core/shell.ts");
const state = await import("../src/core/state.ts");
const dom = await import("../src/core/dom.ts");
const trends = await import("../src/screens/trends.ts");
const rules = await import("../src/screens/rules.ts");
const lines = await import("../src/screens/lines.ts");
const settle = () => new Promise((done) => setImmediate(() => setImmediate(done)));
await settle();
await main.refreshSnapshotNow();
await settle();
const sentAtStart = [...sent];

test("without element timing or animation frames, the main window still asks to be shown soon", async () => {
  await wait(300); // the page's own timers are stand-ins that don't keep the test alive
  globalThis.requestAnimationFrame = requestAnimationFrame;
  assert.ok(asksToShow > 0);
});

/** Opens the window again on a page with nothing loaded, with some answers changed. */
let launches = 0;
async function launch(answers) {
  const before = { ...backend };
  Object.assign(backend, answers);
  rules.setPermanentRules([]);
  rules.setRuleNames(null);
  state.setSiteNames({});
  state.setLastError("");
  state.setActiveTab("session");
  try {
    await import(`../src/main.ts?launch=${++launches}`);
    await settle();
  } finally {
    Object.assign(backend, before);
  }
  return dom.app.innerHTML;
}

/** Runs session `id` for a poll, then ends it. */
async function runSession(id) {
  held.current = id;
  await main.refreshSnapshotNow();
  backend.stop_session();
}

/** A session on screen; the next reading is `change` on top of it, and draws the page again. */
async function reading(current) {
  backend.get_session_snapshot = () => ({ current, settings, storage_notice: null });
  await main.refreshSnapshotNow();
  await settle();
}
const does = (type, event = {}) => heard[type].forEach((listener) => listener({ target: { closest: () => null }, ...event }));

test("the browser's reload keys do nothing, and its menu comes only for copy and paste", () => {
  const stopped = (type, event) => {
    let it = false;
    does(type, { preventDefault: () => { it = true; }, ...event });
    return it;
  };
  const ctrl = { ctrlKey: true }, r = { key: "r", keyCode: 82 };
  for (const reload of [{ key: "F5" }, { key: "F5", ...ctrl }, { ...r, ...ctrl }, { ...r, ...ctrl, shiftKey: true }, { ...r, key: "к", ...ctrl }, { ...r, metaKey: true }, { key: "BrowserRefresh" }]) {
    assert.equal(stopped("keydown", reload), true, JSON.stringify(reload));
  }
  for (const other of [r, { ...r, ...ctrl, altKey: true }, { key: "c", keyCode: 67, ...ctrl }, { key: "v", keyCode: 86, ...ctrl }, { key: "Tab" }, { key: "Enter" }]) {
    assert.equal(stopped("keydown", other), false, JSON.stringify(other));
  }

  const { getSelection } = globalThis;
  const line = { left: 10, right: 50, top: 10, bottom: 20 };
  const menu = (field, x, type) => {
    globalThis.getSelection = () => ({ type, getRangeAt: () => ({ getClientRects: () => [line] }) });
    return !stopped("contextmenu", { target: { matches: () => field }, clientX: x, clientY: 15 });
  };
  try {
    assert.equal(menu(false, 30, "None"), false, "empty space");
    assert.equal(menu(true, 30, "Caret"), true, "a field");
    assert.equal(menu(false, 30, "Range"), true, "selected text");
    assert.equal(menu(false, 70, "Range"), false, "beside the selected text");
  } finally {
    globalThis.getSelection = getSelection;
  }
});

test("a file dropped on the page never opens in its place; text and links go into a text field", () => {
  for (const type of ["dragover", "drop"]) {
    const refused = (field, ...types) => {
      let it = false;
      const dataTransfer = { types, dropEffect: "copy" };
      does(type, { target: { matches: (selector) => selector === ":read-write" && field }, dataTransfer, preventDefault: () => { it = true; } });
      assert.equal(dataTransfer.dropEffect, it ? "none" : "copy");
      return it;
    };
    assert.equal(refused(false, "Files"), true, `${type}: a file beside the fields`);
    assert.equal(refused(true, "Files"), true, `${type}: a file over a field`);
    assert.equal(refused(true, "text/uri-list", "text/plain", "Files"), true, `${type}: a picture from a browser over a field`);
    assert.equal(refused(false, "text/uri-list", "text/plain"), true, `${type}: a link beside the fields`);
    assert.equal(refused(false, "text/plain"), true, `${type}: text beside the fields`);
    assert.equal(refused(true, "text/uri-list", "text/plain"), false, `${type}: a link over a field`);
    assert.equal(refused(true, "text/plain"), false, `${type}: text over a field`);
  }
});

test("a session saved minutes after its end is counted on Home, and opens no report", async () => {
  const before = { ...backend }, was = held.history;
  const { setItem } = localStorage;
  const stored = {};
  localStorage.setItem = (key, value) => { stored[key] = value; };
  state.setActiveTab("session");
  const today = () => dom.app.innerHTML.match(/cal-day is-today"[^>]*aria-label="([^"]*)"/)?.[1];
  const idle = (storage_notice) => () => ({ current: null, settings, storage_notice });
  try {
    backend.get_session_snapshot = idle({ kind: "failed", reason: "the disk is full" });
    await main.refreshSnapshotNow();
    await settle();
    assert.match(dom.app.innerHTML, /notice-storage/);
    assert.match(today(), /no focus/);

    held.history = [past(900), ...was];
    backend.get_session_snapshot = idle(null);
    backend.get_trends = () => ({ weeks: [], has_earlier: false, daily_focus: [{ date: dayKey(new Date()), focus_seconds: 1500 }] });
    await pushes["session-saved-late"]({ event: "session-saved-late", id: 0, payload: [900] });
    await settle();
    assert.doesNotMatch(dom.app.innerHTML, /notice-storage/);
    assert.match(today(), /25m focused/);
    await main.refreshSnapshotNow();
    await settle();
    assert.equal(state.activeTab, "session", "its report opened");
    assert.equal(stored["review.lastOffered"], "900", "its report would open at the next launch");
  } finally {
    Object.assign(backend, before);
    localStorage.setItem = setItem;
    held.history = was;
    await Promise.all([shell.refreshHistory(), trends.refreshTrends()]);
  }
});

test("a page tells the timer window when it loads that Quit asks nothing", () => {
  assert.deepEqual(sentAtStart, [["quit-question", false]]);
});

test("a button held while a reading changes the page is still there for its click", async () => {
  state.setActiveTab("session");
  const mouse = { button: 0 }, space = { key: " " };
  try {
    for (const [down, up] of [
      [["pointerdown", mouse], ["pointerup", mouse]],
      [["pointerdown", mouse], ["pointercancel"]],
      [["pointerdown", mouse], ["blur"]],
      [["keydown", space], ["keyup", space]],
    ]) {
      await reading(running(70));
      dom.app.innerHTML = "the page pressed on";
      does(...down);
      await reading({ ...running(70), goal: "Read on" });
      assert.equal(dom.app.innerHTML, "the page pressed on", `redrawn between ${down[0]} and ${up[0]}`);
      does(...up);
      assert.equal(dom.app.innerHTML, "the page pressed on", `redrawn at ${up[0]}, before the click`);
      await wait(20);
      assert.match(dom.app.innerHTML, /Read on/, `never redrawn after ${up[0]}`);
    }
  } finally {
    backend.get_session_snapshot = snapshotNow;
    await main.refreshSnapshotNow();
  }
});

test("a press whose release is never seen doesn't keep the page from being redrawn", async () => {
  state.setActiveTab("session");
  await reading(running(70));
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    dom.app.innerHTML = "the page pressed on";
    does("pointerdown", { button: 0 });
    await reading({ ...running(70), goal: "Read on" });
    assert.equal(dom.app.innerHTML, "the page pressed on");
    mock.timers.tick(5000);
    mock.timers.tick(1);
    assert.match(dom.app.innerHTML, /Read on/);
  } finally {
    mock.timers.reset();
    backend.get_session_snapshot = snapshotNow;
    await main.refreshSnapshotNow();
  }
});

test("the reading after a reminder, which changes nothing on the page, leaves it alone", async () => {
  state.setActiveTab("session");
  const distracted = (should_nudge) => ({
    ...running(70), metrics: { focused_seconds: 5, nudges: 1 },
    focus: { activity: { kind: "app", key: "chess", label: "Chess" }, markable: true, state: "distracted", distracting: true, matched_rule: { target: "app", value: "chess" }, seconds_on_current_window: 30, interrupt: true, should_nudge, next_nudge_in_seconds: null },
  });
  try {
    await reading(distracted(true));
    dom.app.innerHTML = "the page as it was";
    await reading(distracted(false));
    assert.equal(dom.app.innerHTML, "the page as it was");
  } finally {
    backend.get_session_snapshot = snapshotNow;
    await main.refreshSnapshotNow();
  }
});

test("a session saved only after its start is known by the row it got when it ends", async () => {
  const report = history.sessionReport;
  // Id 0: at its start nothing could be saved. By its end it has a row like any other.
  for (const [row, known] of [[80, 80], [null, 0]]) {
    await reading(running(0));
    backend.get_session_snapshot = snapshotNow;
    if (row) {
      held.history = [past(row), ...held.history];
    }
    await main.refreshSnapshotNow();
    await settle();
    assert.equal(state.lastSessionId, known);
  }
  history.setSessionReport(report);
});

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

test("a practice that caught something ends on the last step, and leaves no session or report", async () => {
  history.setSessionReport(null);
  const saved = [];
  const { setItem } = globalThis.localStorage;
  globalThis.localStorage.setItem = (key, value) => saved.push(`${key}=${value}`);
  for (const [id, caught] of [[60, false], [61, true]]) {
    held.current = id;
    await main.refreshSnapshotNow();
    firstRun.setFirstRunStep("catch");
    firstRun.setFirstRunOpen(true);
    firstRun.setPractice({ id, caught });
    await firstRun.firstRunAction("first-run-end-practice");
    await settle();
    assert.deepEqual([firstRun.practice, held.current, held.history.some((item) => item.id === id), history.sessionReport], [null, null, false, null]);
    assert.ok(firstRun.practiceQuietUntil > Date.now() + 4000, "its closing line stays quiet");
    assert.equal(firstRun.currentFirstRunStep(), caught ? "done" : "catch");
    assert.equal(saved.includes("firstRun.done=1"), caught);
  }
  globalThis.localStorage.setItem = setItem;
  firstRun.setFirstRunOpen(false);
  firstRun.setFirstRunStep(null);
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

/** The Session tab with its live bar: `poll(id)` runs that session, or none, and its reports wait
 *  in `asked` for the test to answer. */
async function liveBar(run) {
  const { querySelector } = document;
  const { get_session_report } = backend;
  const bar = { innerHTML: "" };
  const asked = [];
  document.querySelector = (selector) => (selector === ".live-strip" ? bar : querySelector(selector));
  backend.get_session_report = ({ id }) => new Promise((answer) => {
    asked.push((state) => answer({ id, spans: [{ started_offset_seconds: 0, seconds: 5, state }] }));
  });
  const poll = async (id) => {
    held.current = id;
    await main.refreshSnapshotNow();
    await settle();
  };
  state.setActiveTab("session");
  try {
    await run({ bar, asked, poll });
  } finally {
    document.querySelector = querySelector;
    backend.get_session_report = get_session_report;
    await poll(null);
  }
}

test("the live bar is filled once the session's report arrives, without another tick", () =>
  liveBar(async ({ bar, asked, poll }) => {
    await poll(70);
    assert.deepEqual([asked.length, bar.innerHTML], [1, ""], "asked for as the tab is drawn");
    asked[0]("focused");
    await settle();
    assert.match(bar.innerHTML, /^<i class="strip-on"/);
    assert.equal(asked.length, 1, "painting it asks for no second one");
  }));

test("a report that arrives after its session ended, or for the one before, isn't drawn", () =>
  liveBar(async ({ bar, asked, poll }) => {
    await poll(71);
    await poll(null);
    bar.innerHTML = "as it was";
    asked[0]("focused");
    await settle();
    assert.equal(bar.innerHTML, "as it was", "ended");

    // The next session gets the id of the deleted one before it.
    await poll(71);
    assert.deepEqual([asked.length, bar.innerHTML], [2, ""]);
    await poll(null);
    await poll(71);
    asked[1]("distracted");
    await settle();
    assert.equal(bar.innerHTML, "", "the one before");
    asked[2]("focused");
    await settle();
    assert.match(bar.innerHTML, /^<i class="strip-on"/);

    await poll(72);
    assert.equal(bar.innerHTML, "", "another session, another id");
  }));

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

test("Escape on another tab leaves the report open in History", async () => {
  await history.openHistoryReport(1, false);
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  keydown[0]({ key: "Escape" });
  await settle();
  assert.deepEqual([state.settingsView, history.historyView, history.sessionReport?.id], ["home", "report", 1]);
  state.setActiveTab("history");
  keydown[0]({ key: "Escape" });
  await settle();
  assert.deepEqual([history.historyView, history.sessionReport], ["list", null]);
  state.setActiveTab("session");
});

test("a report waits for the Share popup to close", () => {
  history.setShareOpen(true);
  const waits = main.editorIsOpen();
  history.setShareOpen(false);
  assert.deepEqual([waits, main.editorIsOpen()], [true, false]);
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

test("a launch read that fails doesn't hide what the others brought", async () => {
  const youtube = { target: "website", value: "youtube.com" };
  let accessChecks = 0;
  const fail = (why) => () => {
    throw why;
  };
  const others = {
    get_rules: () => [youtube],
    get_site_names: () => ({ "youtube.com": "YouTube" }),
    get_capture_access: () => ((accessChecks += 1), { platform: "macos", permissions: { accessibility: "granted" } }),
  };
  const page = await launch({ ...others, get_phrase_library: fail("EOF while parsing a value"), get_app_names: fail("disk I/O error") });
  assert.deepEqual([rules.permanentRules, state.siteNames["youtube.com"], accessChecks], [[youtube], "YouTube", 1]);
  assert.match(page, /id="last-error"[^>]*>Supervisor couldn&#039;t read your lines and your names for apps\. Restart it to try again\.</);

  // Damaged lines are set aside: no restart brings them back, and the banner doesn't say one will.
  const text = readFileSync(new URL("../src-tauri/src/storage.rs", import.meta.url), "utf8").match(/"(Something Supervisor had saved[^"]+)"/)[1];
  assert.match(
    await launch({ get_phrase_library: fail(text), get_app_names: fail("disk I/O error") }),
    />Supervisor couldn&#039;t read your names for apps\. Restart it to try again\. Damaged and set aside: your lines\. Supervisor starts without them next time\.</,
  );
  accessChecks = 1;

  // With history off everything read from it fails, and the storage notice alone says so.
  const off = fail("History is off: Supervisor could not open its storage.");
  const noHistory = await launch({
    ...others,
    ...Object.fromEntries(["get_phrase_library", "get_rule_names", "get_app_names", "get_trends", "get_history_week", "get_week_recap"].map((name) => [name, off])),
    get_history: () => [],
    get_session_snapshot: () => ({ ...snapshotNow(), storage_notice: { kind: "off", reason: "the disk is full" } }),
  });
  assert.deepEqual([rules.permanentRules, state.siteNames["youtube.com"], accessChecks], [[youtube], "YouTube", 2]);
  assert.match(noHistory, /History isn&#039;t being saved right now because the disk is full/);
  assert.doesNotMatch(noHistory, /last-error|History is off/);
  // No sessions there doesn't make it a first launch.
  assert.equal(firstRun.firstRunOpen, false);
});

const locked = () => {
  throw "database is locked";
};

test("a new line is never saved over lines that couldn't be read", async () => {
  const saves = [];
  backend.update_phrase_library = ({ library }) => (saves.push(library), library);
  await launch({ get_phrase_library: locked });
  lines.setPhraseEditor({ phraseId: null, tone: "stern", moment: "nudge", text: "Back to it." });
  await lines.linesAction("save-line");
  assert.deepEqual(saves, [], "a library of one line went over the saved ones");
  assert.equal(lines.phraseEditor?.text, "Back to it.");
  assert.deepEqual(toast(), { text: "Your lines couldn't be read, so they can't be changed yet. Restart Supervisor to try again.", problem: true });
  // Read at the next launch, they can be changed.
  await launch({});
  await lines.linesAction("save-line");
  assert.deepEqual(saves.map((library) => library.custom_phrases.map(({ text }) => text)), [["Back to it."]]);
});

test("a new distraction's name is never saved over names that couldn't be read", async () => {
  const netflix = { target: "website", value: "netflix.com" };
  const saves = [];
  await launch({ get_rules: () => [netflix], get_rule_names: locked });
  Object.assign(backend, {
    get_rule_names: locked,
    set_rule_names: ({ names }) => (saves.push(names), names),
    get_rules: () => [netflix],
    update_rules: ({ rules: list }) => list,
    resolve_app_input: () => ({ target: "app", value: "steam" }),
  });
  await rules.handleRuleAction({ dataset: { ruleAction: "add" } });
  rules.ruleEditorInput({ id: "rule-name", value: "Steam" });
  await rules.saveRuleForm();
  assert.deepEqual([saves, rules.ruleEditor?.error], [[], "database is locked"]);
  // Read at last, the names it had are kept.
  backend.get_rule_names = () => ({ "website:netflix.com": "Films" });
  await rules.saveRuleForm();
  assert.equal(rules.ruleEditor, null);
  assert.deepEqual(saves, [{ "website:netflix.com": "Films", "app:steam": "Steam" }]);
  assert.deepEqual(rules.distractions().map(({ name }) => name).sort(), ["Films", "Steam"]);
});

test("a practice that couldn't be removed from History says so, when it ends and at the next launch", async () => {
  const refused = "Couldn't remove the practice from History: database is locked";
  const { delete_session } = backend;
  backend.delete_session = () => {
    throw "database is locked";
  };
  held.current = 62;
  await main.refreshSnapshotNow();
  firstRun.setPractice({ id: 62, caught: false });
  await firstRun.firstRunAction("first-run-end-practice");
  await settle();
  assert.equal(held.history[0].id, 62, "it is still there");
  assert.deepEqual([toast(), state.lastError], [{ text: refused, problem: true }, refused]);

  // Supervisor closed on a practice, and the next launch can't remove it either.
  dom.showFeedback("");
  const { getItem } = globalThis.localStorage;
  globalThis.localStorage.getItem = (key) => (key === "practice.id" ? "62" : getItem(key));
  const page = await launch({});
  globalThis.localStorage.getItem = getItem;
  assert.deepEqual([toast(), state.lastError], [{ text: refused, problem: true }, refused]);
  assert.match(page, /id="last-error"[^>]*>Couldn&#039;t remove the practice from History: database is locked</);

  backend.delete_session = delete_session;
  held.history = held.history.filter((item) => item.id !== 62);
  state.setLastError("");
});

test("Escape on the Quit question answers it, not the popup underneath", async () => {
  const voice = await import("../src/screens/voice.ts");
  const session = await import("../src/screens/session.ts");
  const escape = () => keydown[0]({ key: "Escape" });
  const appEdit = { kind: "app", key: "code", label: "Code", name: "Code", address: "code", distraction: false, wasDistraction: false, sessionIds: [], listable: true, allowed: false, error: "" };
  const popups = {
    "a distraction": [() => rules.handleRuleAction({ dataset: { ruleAction: "add" } }), () => rules.ruleEditor, () => rules.setRuleEditor(null)],
    "a line": [() => lines.setPhraseEditor({ phraseId: null, tone: "stern", moment: "nudge", text: "Back" }), () => lines.phraseEditor, () => lines.setPhraseEditor(null)],
    "a voice popup": [() => voice.voiceAction("open-voice-help"), () => voice.voiceDialog, () => voice.voiceAction("close-voice-help")],
    "an app": [() => history.setAppEdit(appEdit), () => history.appEdit, () => history.setAppEdit(null)],
    "a download": [
      () => {
        backend.get_voice_model_download = () => ({ phase: "downloading", downloaded_bytes: 1, total_bytes: 9, model: {}, runtime: {} });
        return voice.refreshVoiceDownload();
      },
      () => voice.voiceBusy,
      voice.dismissDownloadModal,
    ],
  };
  const left = {};
  for (const [name, [open, isOpen, close]] of Object.entries(popups)) {
    await open();
    session.setQuitConfirmOpen(true);
    escape();
    left[name] = [session.quitConfirmOpen, Boolean(isOpen())];
    session.setQuitConfirmOpen(false);
    close();
  }
  assert.deepEqual(left, Object.fromEntries(Object.keys(popups).map((name) => [name, [false, true]])));
  // And it is drawn over the others.
  history.setAppEdit(appEdit);
  session.setQuitConfirmOpen(true);
  const layer = history.renderModalLayer();
  assert.ok(layer.indexOf("quit-confirm-title") > layer.indexOf("app-edit-title"));
  history.setAppEdit(null);
  session.setQuitConfirmOpen(false);
});

test("the timer window hears whether Quit's question is in front", async () => {
  const session = await import("../src/screens/session.ts");
  const told = [];
  const before = backend["plugin:event|emit"];
  backend["plugin:event|emit"] = ({ event, payload }) => void (event === "quit-question" && told.push(payload));
  try {
    does("blur");
    does("focus");
    assert.deepEqual(told, [], "no question, nothing to say");
    session.setQuitConfirmOpen(true);
    does("blur");
    assert.equal(told.at(-1), false);
    does("focus");
    assert.equal(told.at(-1), true);
    await session.sessionAction("cancel-quit");
    assert.equal(told.at(-1), false);
  } finally {
    backend["plugin:event|emit"] = before;
    session.setQuitConfirmOpen(false);
  }
});

test("a form left open on a Settings page doesn't outlive the page", async () => {
  const settingsPage = await import("../src/screens/settings.ts");
  const webcam = await import("../src/screens/webcam.ts");
  lines.setCustomPhraseSets(["Boss"]);
  backend.start_webcam_preview = () => null;
  const rename = async () => {
    state.setActiveTab("settings");
    state.setSettingsView("voice");
    await lines.linesAction("rename-tone", { dataset: { tone: "Boss" } });
    assert.equal(lines.toneRename?.from, "Boss");
  };
  const distraction = async () => {
    state.setActiveTab("settings");
    state.setSettingsView("home");
    await rules.handleRuleAction({ dataset: { ruleAction: "add" } });
    assert.ok(rules.ruleEditor);
  };
  const open = () => [lines.toneRename, rules.ruleEditor].filter(Boolean).length;
  const ways = {
    "rename, Back": [rename, () => settingsPage.settingsAction("back-settings")],
    "rename, another tab": [rename, () => lines.leaveVoiceScreen()], // what the tab click calls
    "rename, a report": [rename, () => history.openHistoryReport(1)],
    "distraction, Voice page": [distraction, () => settingsPage.settingsAction("open-voice-settings")],
    "distraction, Webcam page": [distraction, () => webcam.webcamAction("open-webcam-settings")],
    "distraction, Voice page from the start screen": [
      async () => {
        const preflight = await import("../src/screens/preflight.ts");
        await preflight.preflightAction("open-preflight");
        await rules.handleRuleAction({ dataset: { ruleAction: "add" } });
      },
      async () => (await import("../src/screens/preflight.ts")).preflightAction("open-voice-from-start"),
    ],
    "distraction, a report": [distraction, () => history.openHistoryReport(1)],
  };
  const left = {};
  for (const [name, [begin, leave]] of Object.entries(ways)) {
    await begin();
    await leave();
    left[name] = open();
    lines.closeToneForms();
    rules.setRuleEditor(null);
  }
  state.setSettingsView("home");
  assert.deepEqual(left, Object.fromEntries(Object.keys(ways).map((name) => [name, 0])));
});

test("every way off a Settings page switches the camera off and lets go of the voice engine", async () => {
  const settingsPage = await import("../src/screens/settings.ts");
  const voice = await import("../src/screens/voice.ts");
  const calls = [];
  backend.stop_webcam_preview = () => void calls.push("camera");
  backend.release_voice_worker = () => void calls.push("engine");
  const tab = (name) => clicked.forEach((listener) => listener({ target: { closest: (selector) => (selector === "[data-tab]" ? { dataset: { tab: name } } : null) } }));
  const ways = { back: () => settingsPage.settingsAction("back-settings"), tab: () => tab("session"), report: () => history.openHistoryReport(1) };
  const seen = {};
  for (const [name, leave] of Object.entries(ways)) {
    for (const page of ["webcam", "voice"]) {
      state.setActiveTab("settings");
      state.setSettingsView(page);
      calls.length = 0;
      await leave();
      await settle();
      seen[`${page}, ${name}`] = [calls.join(), state.settingsView, voice.voiceInfoId];
    }
  }
  backend.stop_webcam_preview = () => null;
  delete backend.release_voice_worker;
  state.setActiveTab("session");
  assert.deepEqual(seen, Object.fromEntries(Object.keys(ways).flatMap((name) => [[`webcam, ${name}`, ["camera", "home", null]], [`voice, ${name}`, ["engine", "home", null]]])));
});

test("a microphone that opens after the recording dialog closed is stopped, and reminders still play", async () => {
  const voice = await import("../src/screens/voice.ts");
  // What the backend holds: a start waits for the microphone question, and clear stops it.
  let microphone = false;
  let answer;
  const recording = { phase: "recording", path: null, bytes: 0, duration_seconds: 0, elapsed_seconds: 0, message: "" };
  backend.start_voice_recording = () => new Promise((done) => (answer = () => ((microphone = true), done(recording))));
  backend.stop_voice_recording = () => ((microphone = false), { ...recording, phase: "error" });
  backend.clear_voice_recording = async () => {
    microphone = false;
    await new Promise((done) => setImmediate(done));
    return { phase: "idle" };
  };
  backend["plugin:event|emit"] = () => null;
  let played = 0;
  globalThis.Audio = class extends EventTarget {
    play() {
      played += 1;
      return Promise.resolve();
    }
    pause() {}
    removeAttribute() {}
  };
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  const spoken = { clip_id: "01_a", phrase_id: "a", path: "a.wav" };
  const after = {};
  for (const [name, whenAnswered] of Object.entries({
    "after it closed": async (closing) => {
      await closing;
      answer();
    },
    "while it closes": async (closing) => {
      answer();
      await closing;
    },
  })) {
    await voice.voiceAction("record-voice");
    const starting = voice.voiceAction("start-recording");
    await settle();
    await whenAnswered(voice.voiceAction("discard-recording"));
    await starting;
    await settle();
    played = 0;
    await voice.playLine(spoken, "nudge");
    after[name] = [voice.recordingOpen, microphone, played];
  }
  assert.deepEqual(after, { "after it closed": [false, false, 1], "while it closes": [false, false, 1] });
  // Still open, it records.
  await voice.voiceAction("record-voice");
  const starting = voice.voiceAction("start-recording");
  await settle();
  answer();
  await starting;
  assert.equal(microphone, true);
  assert.match(voice.renderVoiceDialogs(), /data-action="stop-recording"/);
  await voice.voiceAction("discard-recording");
  assert.deepEqual([voice.recordingOpen, microphone], [false, false]);
});

test("the second half of a double click on End session leaves the Session done card up", async () => {
  const session = await import("../src/screens/session.ts");
  const backdrop = new EventTarget();
  main.bindEvents({ querySelector: (selector) => (selector === ".session-over-backdrop" ? backdrop : null), querySelectorAll: () => [] });
  const click = (detail) => backdrop.dispatchEvent(Object.assign(new Event("click"), { detail }));
  session.setSessionOver({ voice: { name: "Elise", line: "Done.", speaking: false }, session: null });
  click(2);
  assert.ok(session.sessionOver);
  click(1);
  assert.equal(session.sessionOver, null);
});

test("Escape closes every popup, one at a time, from the top down", async () => {
  const load = (name) => import(`../src/screens/${name}.ts`);
  const [voice, session, preflight, overlay] = await Promise.all(["voice", "session", "preflight", "overlay"].map(load));
  const escape = async () => {
    keydown[0]({ key: "Escape" });
    await settle();
    assert.equal(state.lastError, ""); // where an action that threw is shown
  };
  const edit = { kind: "app", key: "code", label: "Code", name: "Code", address: "code", distraction: false, wasDistraction: false, sessionIds: [], listable: true, allowed: false, error: "" };
  backend.get_voice_backend_status = () => ({ model: { installed: true }, runtime: { installed: true }, system: { has_enough_ram: true }, profiles: [] });
  backend.get_voice_model_download = () => ({ phase: "cancelling", downloaded_bytes: 1, total_bytes: 9, model: {}, runtime: {} });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  backend.release_voice_worker = () => null;
  backend.get_focus_days = () => [];
  backend.set_status_window_size = () => 0;
  backend.search_sessions = () => [];
  held.current = 70;
  await main.refreshSnapshotNow();
  // From the top down: how each opens, and whether it is open.
  const layers = {
    "the Quit question": [() => session.setQuitConfirmOpen(true), () => session.quitConfirmOpen],
    "a download that is stopping": [() => voice.refreshVoiceDownload(), () => voice.voiceBusy],
    "Session done": [() => session.setSessionOver({ voice: { speaking: false, voice: "Elise", line: "Done.", moment: "sessionover", turn: 1 }, session: null }), () => session.sessionOver],
    Share: [() => history.setShareOpen(true), () => history.shareOpen],
    "deleting the voice engine": [() => voice.voiceAction("ask-delete-model"), () => voice.modelDeleteOpen],
    "a voice popup": [() => voice.voiceAction("open-model-info"), () => voice.voiceDialog],
    "a new personality": [() => lines.linesAction("new-tone"), () => lines.newToneDraft !== null],
    "a personality's menu": [() => lines.linesAction("toggle-tone-menu"), () => lines.toneMenuOpen],
    "an app": [() => history.setAppEdit(edit), () => history.appEdit],
    "a distraction": [() => rules.handleRuleAction({ dataset: { ruleAction: "add" } }), () => rules.ruleEditor],
    "a line": [() => lines.setPhraseEditor({ phraseId: null, tone: "stern", moment: "nudge", text: "Back" }), () => lines.phraseEditor],
    "deleting history": [() => history.setHistoryConfirm({ kind: "delete-all" }), () => history.historyConfirm],
    "deleting a voice": [() => voice.voiceAction("confirm-delete-voice", { dataset: { profileId: "nan" } }), () => voice.voiceDeleteTargetId],
    "a voice's settings": [() => voice.voiceAction("voice-info", { dataset: { voiceId: "starter-male" } }), () => voice.voiceInfoId],
    "the recording dialog": [() => voice.voiceAction("record-voice"), () => voice.recordingOpen],
    "Edit distractions": [() => session.sessionAction("open-session-rules"), () => session.sessionRulesOpen],
    "Getting started": [() => firstRun.setFirstRunOpen(true), () => firstRun.firstRunOpen],
    "the start screen": [() => preflight.preflightAction("open-preflight"), () => preflight.preflightOpen],
    "the review": [() => session.setSessionReview({ id: 1, saving: false, items: [] }), () => session.sessionReview],
    "a report": [() => history.openHistoryReport(1), () => history.historyView === "report"],
    "the week picker": [() => history.historyAction("toggle-week-picker"), () => history.weekPickerOpen],
    "a search": [() => history.setHistorySearch("Read"), () => history.historySearch],
    "the timer window's More": [() => overlay.setOverlayMoreOpen(true), () => overlay.overlayMoreOpen],
  };
  const names = Object.keys(layers);
  const open = () => names.filter((name) => layers[name][1]());
  state.setActiveTab("history");
  history.setHistoryView("list"); // an earlier test's report
  history.setSessionReport(null);
  assert.deepEqual(open(), []);
  for (const name of names) {
    await layers[name][0]();
    assert.deepEqual(open(), [name]);
    await escape();
    assert.deepEqual(open(), [], `${name} closes`);
  }
  // All at once, though they never are: each press closes only the one on top. Opening some
  // puts others away, so what is missing is opened again, and the download last. A new
  // personality always puts a personality's menu away, so the menu sits this out.
  const all = names.filter((name) => name !== "a personality's menu");
  const [quit, download, ...rest] = all;
  for (let round = 0; round < 4; round += 1) {
    for (const name of [...rest].reverse()) {
      if (!layers[name][1]()) await layers[name][0]();
    }
  }
  await layers[download][0]();
  await layers[quit][0]();
  assert.deepEqual(open(), all);
  const closed = [];
  for (let press = 0; press < all.length; press += 1) {
    const before = open();
    await escape();
    closed.push(before.filter((name) => !layers[name][1]()));
  }
  assert.deepEqual(closed, all.map((name) => [name]));

  // A practice that is running is not walked out on.
  firstRun.setPractice({ id: 70, caught: false });
  firstRun.setFirstRunOpen(true);
  await escape();
  assert.equal(firstRun.firstRunOpen, true);
  firstRun.setPractice(null);
  firstRun.setFirstRunOpen(false);
  state.setActiveTab("session");
  backend.stop_session();
  await main.refreshSnapshotNow();
  await settle();
});

test("a session that ends muted opens its report without a line", async () => {
  const session = await import("../src/screens/session.ts");
  const voice = await import("../src/screens/voice.ts");
  const { Audio } = globalThis;
  const { get_voice_backend_status } = backend;
  const played = [];
  globalThis.Audio = class extends EventTarget {
    paused = true;
    removeAttribute() {}
    play() {
      this.paused = false;
      played.push(this);
      return Promise.resolve();
    }
    pause() {
      this.paused = true;
    }
  };
  const over = lines.phraseBank.filter((phrase) => phrase.tone === "stern" && phrase.moment === "sessionover");
  const clips = over.map((phrase, index) => ({ clip_id: `${index}`, phrase_id: phrase.id, text: phrase.text, path: `${phrase.id}.wav` }));
  const elise = { profile_id: "elise", display_name: "Elise", profile_dir: "", reference_path: "r.wav", tone: "stern", clips };
  backend.get_voice_backend_status = () => ({ model: { installed: true }, runtime: { installed: true }, system: { has_enough_ram: true }, profiles: [elise] });
  const picked = state.draft.voiceId;
  try {
    await voice.refreshVoiceStatus(false);
    firstRun.setPracticeQuietUntil(0);
    for (const [id, muted] of [[90, true], [91, false]]) {
      await runSession(id);
      state.draft.voiceId = voice.availableVoices().find((option) => option.name === "Elise").id;
      await pushes["session-end"]({ event: "session-end", id: 0, payload: muted });
      await wait(50);
      assert.deepEqual([played.length, session.sessionOver !== null, history.sessionReport?.id], muted ? [0, false, id] : [1, true, id]);
    }
  } finally {
    voice.nudgeAudio?.pause();
    session.setSessionOver(null);
    state.draft.voiceId = picked;
    Object.assign(backend, { get_voice_backend_status });
    globalThis.Audio = Audio;
  }
});
