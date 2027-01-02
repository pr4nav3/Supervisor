// What the screens do with typing, answers and data, run on the screens themselves
// (load-screens.mjs stands in for the page and the backend).
import { readdirSync, readFileSync } from "node:fs";
import { mock, test } from "node:test";
import assert from "node:assert/strict";
import { backend, element, toast } from "./load-screens.mjs";

/** The window's own mouse listeners, so a test can press and release. */
const mouse = Object.assign(new EventTarget(), { closest: () => null });
globalThis.addEventListener = (type, ...rest) => /^(pointer|mousedown|keydown)/.test(type) && mouse.addEventListener(type, ...rest);
globalThis.removeEventListener = (type, ...rest) => mouse.removeEventListener(type, ...rest);

/** The report timeline's hover. */
let hoverAt;
document.addEventListener = (type, listener) => type === "mousemove" && (hoverAt = listener);

const rules = await import("../src/screens/rules.ts");
const shell = await import("../src/core/shell.ts");
const dom = await import("../src/core/dom.ts");
const state = await import("../src/core/state.ts");
const history = await import("../src/screens/history.ts");
const report = await import("../src/screens/report.ts");
const voice = await import("../src/screens/voice.ts");
const lines = await import("../src/screens/lines.ts");
const cards = await import("../src/core/cards.ts");
const webcam = await import("../src/screens/webcam.ts");
const home = await import("../src/screens/home.ts");
const trends = await import("../src/screens/trends.ts");
const preflight = await import("../src/screens/preflight.ts");
const session = await import("../src/screens/session.ts");
const firstRun = await import("../src/screens/firstRun.ts");
const settingsPage = await import("../src/screens/settings.ts");
const { addDaysKey, dayKey, thisMondayKey } = await import("../src/core/format.ts");

const nothing = () => {};
shell.wire({ applySnapshot: nothing, bindEvents: nothing, editorIsOpen: () => false, refreshSnapshotNow: nothing, render: nothing, runAction: nothing });
state.setActiveTab("settings");

test("a failed read of the week says so, though Trends beside it is read", async () => {
  const day = { weeks: [], has_earlier: false, daily_focus: [] };
  const later = (answer) => () => new Promise((done) => setImmediate(() => done(answer)));
  backend.get_week_recap = ({ start }) => ({ ...week, start });
  backend.get_app_names = () => ({});
  backend.get_trends = later(day);
  backend.get_history_week = () => {
    throw "The week could not be read.";
  };
  await history.arriveAtWeek();
  assert.equal(state.lastError, "The week could not be read.");
  // Nothing was read, so nothing says there are no sessions.
  assert.doesNotMatch(history.renderHistory(), /Finish a session|Sessions · 0|Nothing to share yet/);
  // Read at last, its error goes, and the page fills.
  backend.get_history_week = ({ weekStart }) => ({ week_start: weekStart, oldest_day: null, sessions: [] });
  await history.arriveAtWeek();
  assert.equal(state.lastError, "");
  assert.match(history.renderHistory(), /Finish a session/);
  // Trends takes back only what it said itself.
  backend.get_trends = () => {
    throw "Trends could not be read.";
  };
  await trends.refreshTrends();
  assert.equal(state.lastError, "Trends could not be read.");
  backend.get_trends = () => day;
  await trends.refreshTrends();
  assert.equal(state.lastError, "");
  state.setLastError("The timer could not be paused.");
  await trends.refreshTrends();
  assert.equal(state.lastError, "The timer could not be paused.");
  state.clearLastError();
});

test("after a long break, the Trends card compares with the empty week before", async () => {
  const thisWeek = thisMondayKey();
  const card = async (weekStart, sessions, weeks, has_earlier) => {
    backend.get_trends = () => ({ weeks, has_earlier, daily_focus: [] });
    backend.get_history_week = ({ weekStart }) => ({ week_start: weekStart, oldest_day: "2024-01-01", sessions: [] });
    backend.get_week_recap = ({ start }) => ({ ...week, start, session_count: sessions, focus_seconds: sessions * 7200 });
    await history.historyAction("pick-week", { dataset: { day: weekStart } });
    await trends.refreshTrends();
    const html = history.renderHistory();
    return ["value", "caption"].map((part) => html.match(new RegExp(`trend-door-${part}">([^<]*)<`))[1].replace(/, so far$/, ""));
  };
  const back = (weeks) => addDaysKey(thisWeek, -7 * weeks);
  const only = [{ start: thisWeek, session_count: 1, focus_seconds: 7200, median_stretch_seconds: null, recovery_median_seconds: null }];
  try {
    assert.deepEqual(await card(thisWeek, 1, only, true), ["↑ 2h 00m", "vs last week"]);
    assert.deepEqual(await card(thisWeek, 0, [], true), ["Quiet", "no sessions this week or last"]);
    assert.deepEqual(await card(back(11), 1, [], true), ["Off the chart", "older weeks are in Trends"]);
    // The oldest week read: what came before it isn't known.
    assert.deepEqual(await card(back(7), 1, only, true), ["Off the chart", "older weeks are in Trends"]);
    assert.deepEqual(await card(thisWeek, 1, only, false), ["First week", "nothing before it"]);
    assert.equal((await card(thisWeek, 0, [], false))[0], "No weeks yet");
  } finally {
    await history.historyAction("pick-week", { dataset: { day: thisWeek } });
  }
});

/** A new rule's editor, with `values` typed into the Name box one after another. */
async function typeName(...values) {
  await rules.handleRuleAction({ dataset: { ruleAction: "add" } });
  for (const value of values) rules.ruleEditorInput({ id: "rule-name", value });
  return rules.ruleEditor;
}
/** Every step of typing `text` a letter at a time, then of backspacing over it. */
const typed = (text) => [...text].map((_, index) => text.slice(0, index + 1));
const backspaced = (text) => typed(text).slice(0, -1).reverse().concat("");

test("a rule named by its address keeps the address when it is renamed", async () => {
  const kept = { site: "reddit.com", siteOn: true, appOn: false };
  const parts = ({ site, siteOn, appOn }) => ({ site, siteOn, appOn });
  assert.deepEqual(parts(await typeName(...typed("reddit.com"), "R", "Reddit stuff")), kept);
  assert.deepEqual(parts(await typeName(...typed("reddit.com"), ...backspaced("reddit.com"), ...typed("Front page"))), kept);
  // A letter too many, corrected before the rename.
  assert.deepEqual(parts(await typeName("reddit.comm", "reddit.com", "R", "Reddit stuff")), kept);
  // A guess still follows the name, and a name alone is still an app.
  assert.deepEqual(parts(await typeName("reddit.com", "old.reddit.com")), { ...kept, site: "old.reddit.com" });
  assert.deepEqual(parts(await typeName(...typed("Steam"))), { site: "", siteOn: false, appOn: true });
});

test("an app whose name goes on after what looked like an address is an app", async () => {
  const app = (name) => ({ site: "", siteOn: false, app: name, appOn: true });
  const parts = ({ site, siteOn, app, appOn }) => ({ site, siteOn, app, appOn });
  assert.deepEqual(parts(await typeName(...typed("Paint.NET 5"))), app("Paint.NET 5"));
  assert.deepEqual(parts(await typeName(...typed("Paint.NET 5"), "Paint.NET ", "Paint.NET 4")), app("Paint.NET 4"));
});

test("an address typed over a guessed one stays on when the rule is renamed", async () => {
  state.setSiteNames({ "netflix.com": "Netflix" });
  const editor = await typeName("Netflix");
  assert.equal(editor.site, "netflix.com");
  rules.ruleEditorInput({ id: "rule-site", value: "netflix.com/browse" });
  rules.ruleEditorInput({ id: "rule-name", value: "Shows" });
  assert.deepEqual([editor.site, editor.siteOn], ["netflix.com/browse", true]);
});

/** Everything a canvas was asked to write. */
function writtenOn(draw) {
  const words = [];
  const context = element();
  context.fillText = (text) => words.push(text);
  context.measureText = () => ({ width: 10 });
  const createElement = document.createElement;
  document.createElement = () => Object.assign(element(), { getContext: () => context });
  try {
    draw();
  } finally {
    document.createElement = createElement;
  }
  return words;
}

const week = {
  start: "2026-12-21", focus_seconds: 684, session_count: 2, longest_stretch_seconds: 342, recovery_median_seconds: null, apps: [],
  buckets: ["2026-12-21", "2026-12-22"].map((label) => ({ label, focus_seconds: 342 })),
};
const row = (id) => ({ id, goal: `Session ${id}`, started_at: "2026-12-21T10:00:00Z", duration_seconds: 342, focus_seconds: 342, nudges: 0, top_hints: [], segments: [] });

test("a session's row never shows more focused time than the session ran", async () => {
  backend.get_history_week = () => ({ week_start: week.start, oldest_day: week.start, sessions: [row(1), row(2)] });
  backend.get_week_recap = () => week;
  backend.get_app_names = () => ({});
  await history.refreshHistoryWeek(false);
  const page = history.renderHistory();
  const figures = (name) => [...page.matchAll(new RegExp(`<dt>${name}</dt><dd>([^<]*)</dd>`, "g"))].map((match) => match[1]);
  assert.deepEqual(figures("Duration"), ["5m 42s", "5m 42s"]);
  assert.deepEqual(figures("Focused"), ["5m 42s", "5m 42s"]);
  // The day's total, from the seconds the rows show: 11m 24s.
  assert.match(page, /11m focused · 2 sessions/);
});

test("the longest stretch reads the same in the report, the week and the share card",  () => {
  assert.match(history.renderHistory(), /Longest stretch<\/span><strong>5m 42s</);
  assert.match(
    report.renderSessionReport({ ...row(1), strictness: "normal", focus_percent: 100, nudge_count: 0, phone_seconds: 0, longest_stretch_seconds: 342, spans: [], events: [], apps: [] }),
    /Longest stretch<\/span><strong>5m 42s</,
  );
  const card = writtenOn(() => cards.drawWeekCard(week));
  assert.equal(card[card.indexOf("LONGEST") + 1], "5m 42s");
});

test("a refusal's toast is red, and the next good one is green again", () => {
  dom.showProblem("Name the session");
  assert.deepEqual(toast(), { text: "Name the session", problem: true });
  dom.showFeedback("Line saved");
  assert.deepEqual(toast(), { text: "Line saved", problem: false });
});

test("picking a personality asks for Generate only when lines lack audio, and says how many", async () => {
  const stern = lines.phraseBank.filter((phrase) => phrase.tone === "stern");
  const pick = async (ready) => {
    const clips = stern.slice(0, ready).map((phrase) => ({ phrase_id: phrase.id, path: `${phrase.id}.wav` }));
    const profile = { profile_id: "elise", display_name: "Elise", profile_dir: "", reference_path: "r.wav", tone: "stern", clips };
    backend.get_voice_backend_status = () => ({ model: { installed: true }, runtime: { installed: true }, system: { has_enough_ram: true }, profiles: [profile] });
    backend.set_voice_tone = () => profile;
    await voice.refreshVoiceStatus(false);
    await lines.linesAction("use-tone", { dataset: { tone: "stern" } });
    return toast().text;
  };
  assert.equal(await pick(stern.length), "Elise speaks like Stern");
  assert.equal(await pick(stern.length - 1), "Elise speaks like Stern. 1 line has no audio yet. Generate it below.");
  assert.equal(await pick(stern.length - 3), "Elise speaks like Stern. 3 lines have no audio yet. Generate them below.");
});

test("History left on this week moves on when a new week starts", async () => {
  const asked = [];
  backend.get_history_week = ({ weekStart }) => (asked.push(weekStart), { week_start: weekStart, oldest_day: "2026-12-01", sessions: [] });
  backend.get_week_recap = ({ start }) => ({ ...week, start });
  backend.get_app_names = () => ({});
  mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 20, 18) }); // Sunday
  try {
    await history.historyAction("history-week-today");
    mock.timers.setTime(new Date(2026, 11, 21, 9).getTime()); // Monday
    await history.refreshHistoryWeek(false);
    // A week the user went back to stays.
    await history.historyAction("history-week-prev");
    await history.refreshHistoryWeek(false);
  } finally {
    mock.timers.reset();
  }
  assert.deepEqual(asked, ["2026-12-14", "2026-12-21", "2026-12-14", "2026-12-14"]);
});

test("the copied day card has the streak the card shows", async () => {
  const ago = (days) => addDaysKey(dayKey(new Date()), -days);
  const started_at = new Date(`${ago(3)}T12:00:00`).toISOString();
  backend.get_trends = () => ({ weeks: [], has_earlier: false, daily_focus: [5, 4, 3].map((days) => ({ date: ago(days), focus_seconds: 3000 })) });
  backend.get_history = () => [{ ...row(1), started_at }];
  backend.get_session_report = () => ({ ...row(1), started_at, focused_seconds: 3000, spans: [], events: [], apps: [] });
  await trends.refreshTrends();
  await shell.refreshHistory();
  await home.ensureDayCard();
  const shown = home.renderDayCard(home.streakDays()).match(/Streak<\/small><strong>([^<]*)</)[1];
  const card = writtenOn(() => void home.homeAction("copy-card"));
  assert.equal(card[card.indexOf("STREAK") + 1], shown);
});

test("the Apps & sites count is the rows it lists", async () => {
  const app = (group, key, seconds) => ({ group, kind: "app", key, label: key, seconds });
  backend.get_history_week = ({ weekStart }) => ({ week_start: weekStart, oldest_day: weekStart, sessions: [row(1)] });
  backend.get_week_recap = ({ start }) => ({
    ...week, start,
    apps: [app("Distractions", "steam", 300), app("Work", "code", 3000), app("Away", "code", 300), app("Away", "untracked", 180)],
  });
  await history.refreshHistoryWeek(false);
  await history.historyAction("history-pane", { dataset: { pane: "apps" } });
  const page = history.renderHistory();
  await history.historyAction("history-pane", { dataset: { pane: "sessions" } });
  assert.equal(Number(page.match(/Apps &amp; sites · (\d+)/)[1]), page.match(/class="recap-app-row/g).length);
});

/** The Voice page on Elise as Stern, with `clips` on disk. */
async function voicePage(clips = []) {
  const profile = { profile_id: "elise", display_name: "Elise", profile_dir: "", reference_path: "r.wav", tone: "stern", clips };
  backend.get_voice_backend_status = () => ({ model: { installed: true }, runtime: { installed: true }, system: { has_enough_ram: true }, profiles: [profile] });
  backend.update_phrase_library = ({ library }) => library;
  await voice.refreshVoiceStatus(false);
}

/** Adds a line without generating it; the line as saved. */
async function addLine(text) {
  lines.setPhraseEditor({ phraseId: null, tone: "stern", moment: "nudge", text });
  await lines.linesAction("save-line");
  return lines.effectivePhrases().at(-1);
}

test("a long line's id comes back from the voice engine unchanged", async () => {
  await voicePage();
  // chatterbox_nano_worker.py slugify(): what the engine names the line's file.
  const engineName = (id) => id.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  const { id } = await addLine("You told yourself you would finish this chapter before dinner, so finish it.");
  assert.equal(engineName(id), id);
  const again = await addLine("You told yourself you would finish this chapter before dinner, now go.");
  assert.equal(engineName(again.id), again.id);
  assert.notEqual(again.id, id);
});

test("a new line never picks up the audio of a deleted one", async () => {
  lines.setCustomPhrases([]);
  await voicePage();
  const old = await addLine("Вернись к работе");
  await voicePage([{ clip_id: `01_${old.id}`, phrase_id: old.id, path: `01_${old.id}.wav` }]);
  lines.setPhraseEditor({ phraseId: old.id, tone: "stern", moment: "nudge", text: old.text, confirmDelete: true });
  await lines.linesAction("delete-phrase", { dataset: { phraseId: old.id } });
  const added = await addLine("Положи телефон");
  assert.equal(voice.clipForPhrase(voice.clipsVoice(), added), null, "the old line's audio plays under the new words");
});

test("deleting a line or a personality deletes its audio too", async () => {
  lines.setCustomPhrases([]);
  await voicePage();
  const deleted = mock.fn(({ lineIds }) => {
    const [profile] = backend.get_voice_backend_status().profiles;
    return [{ ...profile, clips: profile.clips.filter((clip) => !lineIds.includes(clip.phrase_id)) }];
  });
  backend.delete_lines_audio = deleted;
  const own = await addLine("Eyes on the page.");
  const other = await addLine("Back to it.");
  await voicePage([own, other].map(({ id }) => ({ clip_id: `01_${id}`, phrase_id: id, path: `01_${id}.wav` })));
  const remove = async (id) => {
    lines.setPhraseEditor({ phraseId: id, tone: "stern", moment: "nudge", text: "x", confirmDelete: true });
    await lines.linesAction("delete-phrase", { dataset: { phraseId: id } });
  };
  await remove(own.id);
  assert.deepEqual(deleted.mock.calls.map((call) => call.arguments[0].lineIds), [[own.id]]);
  assert.deepEqual(voice.voiceBackend.profiles[0].clips.map((clip) => clip.phrase_id), [other.id]);

  // A personality takes all its lines' audio, and no other's.
  lines.setCustomPhraseSets(["Coach"]);
  lines.setCustomPhrases([other, { ...own, id: "custom_a", tone: "Coach" }, { ...own, id: "custom_b", tone: "Coach" }]);
  await lines.linesAction("delete-tone", { dataset: { tone: "Coach" } });
  assert.deepEqual(deleted.mock.calls.at(-1).arguments[0].lineIds, ["custom_a", "custom_b"]);

  // Audio that can't be removed is said; the line is deleted all the same.
  backend.delete_lines_audio = () => Promise.reject("Some of the deleted audio could not be removed.");
  await remove(other.id);
  assert.equal(voice.voiceError, "Some of the deleted audio could not be removed.");
  assert.ok(!lines.effectivePhrases().some((phrase) => phrase.id === other.id));
  voice.setVoiceError("");
  backend.delete_lines_audio = () => [];
});

test("the camera preview comes back on the processor when the GPU can't run the models", async () => {
  const calls = [];
  backend.start_webcam_preview = () => void calls.push("start");
  backend.stop_webcam_preview = () => void calls.push("stop");
  backend.list_cameras = () => ["Camera"];
  state.settings.webcam_enabled = true;
  state.settings.webcam_gpu = true;
  await webcam.webcamAction("open-webcam-settings");
  webcam.applyWebcamFrame({ error: "GPU mode: DmlExecutionProvider could not start", jpeg: "", face_in_frame: false, phone_in_frame: false, detected: true });
  await new Promise((done) => setImmediate(done));
  assert.deepEqual(calls, ["start", "stop", "start"]);
  await webcam.stopWebcamPreview();
});

/** Audio elements that take `ms` to start and refuse play() when paused before that. */
const opened = [];
function slowAudio(ms) {
  const playing = new Set();
  globalThis.Audio = class extends EventTarget {
    paused = true;
    constructor(url) {
      super();
      this.url = url;
      opened.push(url);
    }
    removeAttribute() {}
    play() {
      this.paused = false;
      return new Promise((resolve, reject) => {
        this.stop = () => reject(new DOMException("interrupted by pause()", "AbortError"));
        setTimeout(() => {
          if (!this.paused) {
            playing.add(this);
            resolve();
          }
        }, ms);
      });
    }
    pause() {
      if (this.paused) return;
      this.paused = true;
      playing.delete(this);
      this.stop?.();
      setTimeout(() => this.dispatchEvent(new Event("pause"))); // queued, as a browser does
    }
  };
  return playing;
}
const press = (path) => voice.voiceAction("play-clip", { dataset: { clipPath: path } });
/** Unlike the page's own timers, this one keeps the test waiting. */
const wait = (ms) => new Promise((done) => setTimeout(done, ms).ref());

test("a second press while a line is starting plays one voice and shows no error", async (t) => {
  const playing = slowAudio(20);
  const errors = t.mock.method(console, "error", () => {});
  const first = press("a.wav");
  await wait(5);
  await Promise.race([Promise.all([first, press("b.wav")]), wait(500)]);
  assert.equal(errors.mock.callCount(), 0);
  assert.equal(playing.size, 1);
  await Promise.race([Promise.all([press("c.wav"), press("d.wav")]), wait(500)]);
  assert.equal(playing.size, 1);
});

test("a voice sample and a reminder cut each other off without mixing up", async () => {
  const playing = slowAudio(1);
  const heard = () => [...playing].map((audio) => audio.url);
  const cards = [];
  backend["plugin:event|emit"] = ({ payload }) => void cards.push(payload);
  const line = { clip_id: "1", phrase_id: "x", path: "line.wav" };
  const button = { dataset: { clipPath: "sample.wav" }, classList: { toggle: (_, on) => (button.on = on) }, setAttribute: nothing, closest: () => null };
  const speaking = () => (voice.paintPlayingClip({ querySelectorAll: () => [button] }), button.on);
  try {
    // A reminder cuts in on a sample: the sample's button lets go, and leaving the page leaves the reminder.
    await press("sample.wav");
    assert.equal(speaking(), true);
    await voice.playLine(line, "nudge");
    await wait(5);
    assert.deepEqual([speaking(), heard()], [false, ["line.wav"]]);
    voice.stopClip();
    assert.deepEqual(heard(), ["line.wav"]);
    // A sample cuts in on a reminder: its card stops saying it speaks, and still has its own line to replay.
    await press("sample.wav");
    await wait(5);
    assert.deepEqual([heard(), cards.at(-1).speaking, voice.nudgeAudio.url], [["sample.wav"], false, "line.wav"]);
    // Both starting together: only one is heard.
    voice.stopClip();
    await Promise.race([Promise.all([voice.playLine(line, "nudge"), press("sample.wav")]), wait(50)]);
    await wait(5);
    assert.deepEqual([heard().length, speaking()], [1, heard()[0] === "sample.wav"]);
    voice.nudgeAudio.pause();
    voice.stopClip();
    await wait(5);
    assert.deepEqual([heard(), speaking()], [[], false]);
  } finally {
    delete backend["plugin:event|emit"];
  }
});

test("a reminder's card stops saying it speaks when a voice sample is played over it", async () => {
  const playing = slowAudio(1);
  const cards = [];
  backend["plugin:event|emit"] = ({ payload }) => void cards.push(payload.speaking);
  await voice.playLine({ clip_id: "1", phrase_id: "x", path: "line.wav" }, "nudge");
  assert.equal(cards.at(-1), true);
  await press("sample.wav");
  await wait(5);
  assert.equal(cards.at(-1), false);
  // The card's replay plays what this holds: the reminder's own line, not the sample.
  assert.equal(voice.nudgeAudio.url, "line.wav");
  voice.stopClip();
  await wait(5);
  assert.equal(playing.size, 0);
  delete backend["plugin:event|emit"];
});

test("nothing plays into a new recording", async () => {
  const playing = slowAudio(0);
  backend["plugin:event|emit"] = nothing;
  const atStart = [];
  backend.start_voice_recording = () => (atStart.push(playing.size), { phase: "recording", elapsed_seconds: 0 });
  backend.stop_voice_recording = () => ({ phase: "recorded", path: "r.wav", bytes: 9, duration_seconds: 9 });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  await voicePage();
  for (const play of [() => press("sample.wav"), () => voice.playLine({ clip_id: "1", phrase_id: "x", path: "line.wav" }, "nudge")]) {
    await voice.voiceAction("record-voice");
    await play();
    assert.equal(playing.size, 1);
    await voice.voiceAction("start-recording");
    await voice.voiceAction("discard-recording");
  }
  assert.deepEqual(atStart, [0, 0]);
  await wait(5); // for the last pause to be reported
  delete backend["plugin:event|emit"];
});

test("a line still loading when the microphone is turned on stays out of the recording", async () => {
  const playing = slowAudio(0);
  const cards = [];
  backend["plugin:event|emit"] = ({ payload }) => void cards.push(payload);
  backend.start_voice_recording = () => ({ phase: "recording", elapsed_seconds: 0 });
  backend.stop_voice_recording = () => ({ phase: "recorded", path: "r.wav", bytes: 9, duration_seconds: 9 });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  await voicePage();
  await voice.voiceAction("record-voice");
  const line = voice.playLine({ clip_id: "1", phrase_id: "x", path: "line.wav" }, "nudge");
  await voice.voiceAction("start-recording");
  const played = await line;
  await wait(5);
  const heard = playing.size;
  voice.nudgeAudio.pause();
  await voice.voiceAction("discard-recording");
  await wait(5);
  delete backend["plugin:event|emit"];
  assert.deepEqual([played, heard], [false, 0]);
  assert.equal(cards.at(-1).pending, undefined); // its card isn't left waiting for it
});

test("a voice's card follows its lines as they are added and deleted", async () => {
  const parts = { applySnapshot: nothing, bindEvents: nothing, editorIsOpen: () => false, refreshSnapshotNow: nothing, runAction: nothing };
  await voicePage();
  const all = lines.effectivePhrases().filter((phrase) => phrase.tone === "stern");
  const clips = all.map(({ id }) => ({ clip_id: id, phrase_id: id, path: `${id}.wav` }));
  const status = backend.get_voice_backend_status();
  backend.get_voice_backend_status = () => ({ ...status, profiles: [...status.profiles, { ...status.profiles[0], profile_id: "nan", display_name: "Nan", clips }] });
  await voice.refreshVoiceStatus(false);
  let card = "";
  const draw = () => (card = voice.renderVoiceCard(voice.availableVoices().find((item) => item.profile?.profile_id === "nan")));
  shell.wire({ ...parts, render: draw });
  try {
    draw();
    assert.match(card, /data-action="select-voice"/);
    assert.doesNotMatch(card, /lines ready/);
    const { id } = await addLine("Eyes on the page.");
    assert.match(card, new RegExp(`${all.length} of ${all.length + 1} lines ready`));
    lines.setPhraseEditor({ phraseId: id, tone: "stern", moment: "nudge", text: "Eyes on the page.", confirmDelete: true });
    await lines.linesAction("delete-phrase", { dataset: { phraseId: id } });
    assert.doesNotMatch(card, /lines ready/);
  } finally {
    shell.wire({ ...parts, render: nothing });
  }
});

test("the lines panel stays on a voice just recorded", async () => {
  const saved = { profile_id: "nan", display_name: "Nan", profile_dir: "", reference_path: "nan/reference.wav", tone: null, clips: [] };
  backend.start_voice_recording = () => ({ phase: "recorded", path: "recordings/1.wav", bytes: 9, duration_seconds: 20, elapsed_seconds: 20, message: "" });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  backend.save_voice_reference_from_path = () => saved;
  await voicePage();
  const before = backend.get_voice_backend_status();
  const picked = state.draft.voiceId;
  state.draft.voiceId = "starter-female";
  backend.get_voice_backend_status = () => ({ ...before, profiles: [...before.profiles, saved] });
  await voice.voiceAction("record-voice");
  await voice.voiceAction("start-recording");
  await voice.voiceAction("save-recorded-voice");
  assert.equal(voice.clipsVoice().name, "Nan");
  await voice.refreshVoiceStatus(false); // as after Generate, or a second into a session
  assert.equal(voice.clipsVoice().name, "Nan");
  state.draft.voiceId = picked;
});

test("a voice recorded again under a deleted one's name plays the new recording", async () => {
  slowAudio(0);
  const saved = { profile_id: "voice_3", display_name: "Voice 3", profile_dir: "", reference_path: "voice_3/reference.wav", tone: null, clips: [] };
  backend.start_voice_recording = () => ({ phase: "recorded", path: "recordings/1.wav", bytes: 9, duration_seconds: 20, elapsed_seconds: 20, message: "" });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  backend.save_voice_reference_from_path = () => saved;
  opened.length = 0;
  for (let take = 0; take < 2; take += 1) {
    await voicePage(); // the first take's voice was deleted
    await voice.voiceAction("record-voice"); // the microphone button is in this dialog
    await voice.voiceAction("start-recording");
    await voice.voiceAction("save-recorded-voice");
    await press(saved.reference_path);
    await press(saved.reference_path); // stops it
    await wait(5);
  }
  assert.equal(new Set(opened).size, 2);
});

test("a program's name with a dot is an app, not a website", async () => {
  state.setAppNames({ discord: "Discord", "battle.net": "Battle.net" });
  for (const name of ["Discord.exe", "Battle.net"]) {
    const { site, siteOn, app, appOn } = await typeName(...typed(name));
    assert.deepEqual({ site, siteOn, app, appOn }, { site: "", siteOn: false, app: name, appOn: true });
  }
});

test("Counts as Work takes an app off the list when its rule was typed by name", async () => {
  const work = async (listed, key, label) => {
    let saved = null;
    state.setAppNames({ [key]: label });
    backend.get_rules = () => listed.map((value) => ({ target: "app", value }));
    backend.update_rules = ({ rules: list }) => (saved = list);
    backend.reclassify_session_app = () => ({ id: 7 });
    history.setAppEdit({ kind: "app", key, label, name: label, address: key, distraction: false, wasDistraction: true, sessionIds: [7], listable: true, allowed: false, error: "" });
    await history.saveAppEdit();
    return saved?.map((rule) => rule.value);
  };
  assert.deepEqual(await work(["WhatsApp"], "whatsapp.root", "WhatsApp"), []);
  // "code" is another app's own key, which only shares the name.
  assert.deepEqual(await work(["code", "code_fork"], "code_fork", "Code"), ["code"]);
});

test("a new address is saved for a distraction, and refused for a site that isn't one", async () => {
  const listed = [{ target: "website", value: "youtube.com" }, { target: "website", value: "reddit.com" }];
  const change = async (key, address, counts) => {
    let saved = null;
    let renamed = false;
    dom.showFeedback("");
    state.setSiteNames({});
    backend.resolve_rule_input = ({ text }) => ({ target: "website", value: text });
    backend.get_rules = () => listed;
    backend.update_rules = ({ rules: list }) => (saved = list);
    backend.set_site_name = () => ((renamed = true), {});
    backend.reclassify_session_app = () => ({ id: 7 });
    history.setAppEdit({ kind: "website", key, label: key, name: "My site", address, distraction: false, wasDistraction: false, sessionIds: [7], listable: true, allowed: false, error: "", ...counts });
    await history.saveAppEdit();
    const refused = history.appEdit?.error;
    history.setAppEdit(null);
    return refused ? [refused, saved, renamed, toast().text] : saved?.map((rule) => rule.value);
  };
  const refusal = (key) => [`Only a distraction's address can be changed. Choose Distraction, or put ${key} back.`, null, false, ""];
  assert.deepEqual(await change("github.com", "gist.github.com"), refusal("github.com"));
  // An address that is on the list stays on it.
  assert.deepEqual(await change("github.com", "youtube.com"), refusal("github.com"));
  assert.deepEqual(await change("reddit.com", "youtube.com", { wasDistraction: true }), refusal("reddit.com"));
  assert.deepEqual(await change("github.com", "gist.github.com", { distraction: true }), ["gist.github.com", "youtube.com", "reddit.com"]);
  // In Work, but on the list: allowed once that session.
  assert.deepEqual(await change("reddit.com", "old.reddit.com", { allowed: true }), ["old.reddit.com", "youtube.com"]);
  // A distraction in that week whose rule is gone since.
  assert.deepEqual(await change("x.com", "x.com/home", { distraction: true, wasDistraction: true }), ["x.com/home", "youtube.com", "reddit.com"]);
});

test("a distraction whose app shares its name can still be renamed", async () => {
  const teams = { target: "app", value: "ms-teams" };
  state.setAppNames({ teams: "Microsoft Teams", "ms-teams": "Microsoft Teams" });
  rules.setPermanentRules([teams]);
  rules.setRuleNames({});
  backend.resolve_app_input = () => {
    throw "More than one app is called Microsoft Teams. Rename one of them from a session report first.";
  };
  backend.get_rules = () => [teams];
  backend.update_rules = ({ rules: list }) => list;
  let named = null;
  backend.set_rule_names = ({ names }) => (named = names);
  await rules.handleRuleAction({ dataset: { ruleAction: "edit", ruleIndex: "0" } });
  rules.ruleEditorInput({ id: "rule-name", value: "Work chat" });
  await rules.saveRuleForm();
  assert.deepEqual(named, { "app:ms-teams": "Work chat" });
});

test("Cancel as a line finishes makes no more lines", async () => {
  await voicePage();
  let made = 0;
  backend.cancel_voice_generation = () => null;
  backend.get_voice_generation_status = () => null;
  backend.generate_voice_clips = async () => {
    made += 1;
    await lines.linesAction("cancel-clip-queue"); // the line was already done
    return { profile_id: "elise", display_name: "Elise", profile_dir: "", reference_path: "r.wav", tone: "stern", clips: [] };
  };
  await lines.linesAction("generate-missing");
  assert.equal(made, 1);
  assert.equal(lines.clipQueue, null);
});

test("switching the webcam off while it starts stops it", async () => {
  const calls = [];
  let started;
  backend.start_webcam_preview = () => (calls.push("start"), new Promise((done) => (started = done)));
  backend.stop_webcam_preview = () => void calls.push("stop");
  backend.update_settings = ({ update }) => ({ ...state.settings, ...update });
  state.settings.webcam_enabled = true;
  void webcam.webcamAction("open-webcam-settings");
  await new Promise((done) => setImmediate(done));
  await webcam.setWebcamEnabled(false);
  calls.length = 0;
  started(); // the camera came on after the switch went off
  await new Promise((done) => setImmediate(done));
  assert.deepEqual(calls, ["stop"]);
});

test("the Webcam page opened again doesn't show the last visit's picture as live", async () => {
  const seen = { error: null, jpeg: "AAAA", face_in_frame: true, phone_in_frame: true, detected: true };
  backend.start_webcam_preview = nothing;
  // A picture already on its way still lands while the camera is being stopped.
  backend.stop_webcam_preview = () => webcam.applyWebcamFrame(seen);
  state.settings.webcam_enabled = true;
  await webcam.webcamAction("open-webcam-settings");
  webcam.applyWebcamFrame(seen);
  assert.match(webcam.renderWebcamSettings(), /is-live/);
  await webcam.stopWebcamPreview();
  assert.doesNotMatch(webcam.renderWebcamSettings(), /is-live|Your phone or watch is out/);
});

test("another camera picked after a failed start is tried, and a failure still says so", async () => {
  let starts = 0;
  let works = false;
  backend.start_webcam_preview = () => {
    starts += 1;
    if (!works) throw "Camera access is off.";
  };
  backend.stop_webcam_preview = nothing;
  backend.update_settings = ({ update }) => ({ ...state.settings, ...update });
  state.settings.webcam_enabled = true;
  await webcam.webcamAction("open-webcam-settings");
  assert.deepEqual([starts, webcam.webcamError], [1, "Camera access is off."]);
  await webcam.setWebcamCamera(1);
  assert.deepEqual([starts, webcam.webcamError], [2, "Camera access is off."]);
  works = true;
  await webcam.setWebcamCamera(0);
  assert.deepEqual([starts, webcam.webcamError], [3, ""]);
  works = false; // a running preview whose restart fails
  await webcam.setWebcamGpu(false);
  assert.deepEqual([starts, webcam.webcamError], [4, "Camera access is off."]);
  // Off, or left for another page, the camera stays off.
  state.settings.webcam_enabled = false;
  await webcam.setWebcamCamera(1);
  assert.equal(starts, 4);
});

test("a click that closes the personality menu still lands on what was clicked", async () => {
  const parts = { applySnapshot: nothing, editorIsOpen: () => false, refreshSnapshotNow: nothing, render: nothing, runAction: nothing };
  const redrawn = mock.fn();
  await voicePage();
  await lines.linesAction("toggle-tone-menu");
  assert.equal(lines.toneMenuOpen, true);
  shell.wire({ ...parts, bindEvents: redrawn });
  mouse.dispatchEvent(new Event("pointerdown"));
  assert.equal(redrawn.mock.callCount(), 0, "the pressed button was replaced before its click");
  mouse.dispatchEvent(new Event("pointerup"));
  assert.equal(redrawn.mock.callCount(), 0);
  await new Promise((done) => setTimeout(done, 5).ref());
  assert.deepEqual([lines.toneMenuOpen, redrawn.mock.callCount()], [false, 1]);
  shell.wire({ ...parts, bindEvents: nothing });
});

test("keyboard focus stays in a dialog whose pressed button was redrawn", () => {
  const { getElementById, querySelectorAll, activeElement } = document;
  const nobody = { id: "", closest: () => null };
  /** A dialog with these buttons, by action; `*` marks the primary one, `!` a disabled one. */
  const dialog = (title, ...actions) => {
    const panel = { className: "modal-panel", getAttribute: () => title, contains: (button) => button.panel === panel };
    panel.buttons = actions.map((name) => {
      const action = name.replace(/[*!]/, "");
      const button = { id: "", tagName: "BUTTON", dataset: { action }, classList: { contains: () => name.endsWith("*") }, disabled: name.endsWith("!"), panel, closest: () => panel };
      return Object.assign(button, { focus: () => button.disabled || (document.activeElement = button) });
    });
    panel.querySelectorAll = () => panel.buttons;
    panel.querySelector = (selector) => (selector === "[autofocus]" ? null : panel.buttons[0]);
    return panel;
  };
  let open = [];
  const paint = (...next) =>
    ((document.getElementById = (id) => (id === "layer" ? { set innerHTML(_) { open = next; if (document.activeElement.panel) document.activeElement = nobody; } } : null)), shell.paintSlot("layer", ""));
  const focused = () => document.activeElement.dataset?.action;
  document.querySelectorAll = (selector) => (selector === ".modal-panel" ? open : []);
  document.body = nobody;
  document.activeElement = nobody;
  try {
    paint(dialog("steps", "skip", "back", "next*"));
    assert.equal(focused(), "skip"); // a dialog that opens takes focus, as before
    document.activeElement = open[0].buttons[2];
    paint(dialog("steps", "skip", "back", "next*"));
    assert.equal(focused(), "next");
    paint(dialog("steps", "skip", "back", "start*"));
    assert.equal(focused(), "start", "with its button gone, the dialog's main one has focus, not Skip");
    paint(dialog("steps", "start!", "end"));
    assert.equal(focused(), "end");
    Object.assign(document.activeElement, { tagName: "INPUT" });
    paint(dialog("steps", "start*", "end"));
    assert.equal(focused(), undefined, "typing never moves on to a button");
    paint(dialog("steps", "end"), dialog("sure", "cancel", "go*"));
    assert.equal(focused(), "cancel", "a second dialog on top still takes focus");
    paint();
    assert.equal(focused(), undefined);
  } finally {
    Object.assign(document, { getElementById, querySelectorAll, activeElement });
  }
});

test("a reminder due while the microphone is still opening stays quiet", async () => {
  const playing = slowAudio(0);
  backend["plugin:event|emit"] = nothing;
  let allow;
  backend.start_voice_recording = () => new Promise((done) => (allow = () => done({ phase: "recording", elapsed_seconds: 0 })));
  backend.stop_voice_recording = () => ({ phase: "recorded" });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  const line = { clip_id: "1", phrase_id: "x", path: "line.wav" };
  await voicePage();
  await voice.voiceAction("record-voice");
  const starting = voice.voiceAction("start-recording"); // macOS asks the user first
  assert.equal(await voice.playLine(line, "nudge"), false);
  assert.equal(playing.size, 0);
  allow();
  await starting;
  await voice.voiceAction("discard-recording");
  // With the dialog closed, or the microphone refused, reminders speak again.
  backend.start_voice_recording = () => {
    throw "Microphone access is off.";
  };
  await voice.voiceAction("record-voice");
  await voice.voiceAction("start-recording");
  assert.equal(await voice.playLine(line, "nudge"), true);
  voice.nudgeAudio.pause();
  await voice.voiceAction("discard-recording");
  await wait(5);
  delete backend["plugin:event|emit"];
});

test("recording again keeps the name typed for the voice", async () => {
  backend.start_voice_recording = () => ({ phase: "recording", elapsed_seconds: 0 });
  backend.stop_voice_recording = () => ({ phase: "recorded", path: "r.wav", bytes: 9, duration_seconds: 9 });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  await voicePage();
  const record = async (first) => {
    await voice.voiceAction(first);
    await voice.voiceAction("stop-recording");
    return voice.recordedVoice.name;
  };
  await voice.voiceAction("record-voice");
  const offered = await record("start-recording");
  voice.recordedVoice.name = "Nan";
  assert.equal(await record("rerecord-voice"), "Nan");
  assert.equal(await record("rerecord-voice"), "Nan");
  await voice.voiceAction("discard-recording");
  // Another voice starts from the offered name again.
  await voice.voiceAction("record-voice");
  assert.equal(await record("start-recording"), offered);
  await voice.voiceAction("discard-recording");
});

test("the name offered for a new voice counts only recorded ones, and is never taken", async () => {
  backend.start_voice_recording = () => ({ phase: "recorded", path: "r.wav", bytes: 9, duration_seconds: 9, elapsed_seconds: 9 });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  await voicePage();
  const status = backend.get_voice_backend_status();
  const offered = async (...names) => {
    const profiles = ["Derek", "Elise", ...names].map((name) => ({ ...status.profiles[0], profile_id: name.toLowerCase(), display_name: name }));
    backend.get_voice_backend_status = () => ({ ...status, profiles });
    await voice.refreshVoiceStatus(false);
    await voice.voiceAction("record-voice");
    await voice.voiceAction("start-recording");
    const { name } = voice.recordedVoice;
    await voice.voiceAction("discard-recording");
    return name;
  };
  assert.equal(await offered(), "Voice 1");
  assert.equal(await offered("Voice 1", "voice 2", "Voice 4"), "Voice 3");
});

test("Play pressed twice quickly on a recording is no failure", async (t) => {
  const playing = slowAudio(20);
  const errors = t.mock.method(console, "error", nothing);
  backend.start_voice_recording = () => ({ phase: "recorded", path: "r.wav", bytes: 9, duration_seconds: 9, elapsed_seconds: 9 });
  backend.clear_voice_recording = () => ({ phase: "idle" });
  await voicePage();
  await voice.voiceAction("record-voice");
  await voice.voiceAction("start-recording");
  const first = voice.voiceAction("toggle-voice-preview");
  await voice.voiceAction("toggle-voice-preview");
  await Promise.race([first, wait(100)]);
  assert.deepEqual([voice.voiceError, errors.mock.callCount(), playing.size], ["", 0, 0]);
  await voice.voiceAction("discard-recording");
});

/** One of the Voice page's name forms, typed into and submitted as a user would. */
async function submitForm(form, input, value) {
  const heard = {};
  lines.bindClipsControls({ querySelector: (selector) => ({ addEventListener: (type, listener) => (heard[`${selector} ${type}`] = listener) }) });
  heard[`${input} input`]({ target: { value } });
  heard[`${form} submit`]({ preventDefault: nothing });
  await new Promise((done) => setImmediate(done));
}

test("a personality can be renamed to change only its capitals", async () => {
  await voicePage();
  backend.set_voice_tone = ({ tone }) => ({ ...backend.get_voice_backend_status().profiles[0], tone });
  const own = () => lines.phraseToneOrder().filter((tone) => /^coach$/i.test(tone));
  await lines.linesAction("new-tone");
  await submitForm("#new-tone", "#new-tone-input", "coach");
  assert.deepEqual(own(), ["coach"]);
  await lines.linesAction("rename-tone", { dataset: { tone: "coach" } });
  await submitForm("#tone-rename", "#tone-rename-input", "Coach");
  assert.deepEqual([own(), lines.toneRename], [["Coach"], null]);
  // Another personality's name is still refused.
  await lines.linesAction("rename-tone", { dataset: { tone: "Coach" } });
  await submitForm("#tone-rename", "#tone-rename-input", "STERN");
  assert.deepEqual([own(), toast().problem], [["Coach"], true]);
  await lines.linesAction("delete-tone", { dataset: { tone: "Coach" } });
  lines.closeToneForms();
});

test("a line made again for the selected voice says so, not that the voice can be selected", async () => {
  await voicePage();
  const ids = lines.effectivePhrases().filter((phrase) => phrase.tone === "stern").map(({ id }) => id);
  const status = backend.get_voice_backend_status();
  const nan = { ...status.profiles[0], profile_id: "nan", display_name: "Nan", clips: ids.map((id) => ({ clip_id: id, phrase_id: id, path: `${id}.wav` })) };
  backend.get_voice_backend_status = () => ({ ...status, profiles: [...status.profiles, nan] });
  backend.generate_voice_clips = () => nan;
  await voice.refreshVoiceStatus(false);
  await voice.voiceAction("set-up-clips", { dataset: { voiceId: "profile:nan" } });
  voice.setPickWhenReady(null);
  const picked = state.draft.voiceId;
  const made = async (voiceId) => {
    state.draft.voiceId = voiceId;
    await lines.linesAction("generate-clip", { dataset: { phraseId: ids[0] } });
    return toast().text;
  };
  assert.equal(await made(picked), "Nan is ready to select");
  assert.equal(await made("profile:nan"), "Line ready");
  state.draft.voiceId = picked;
});

test("the New personality popup closes after Create, even with no voice read yet", async () => {
  await voicePage();
  const status = backend.get_voice_backend_status();
  backend.get_voice_backend_status = () => ({ ...status, profiles: [] });
  await voice.refreshVoiceStatus(false);
  const drawn = mock.fn();
  const parts = { applySnapshot: nothing, bindEvents: nothing, editorIsOpen: () => false, refreshSnapshotNow: nothing, runAction: nothing };
  shell.wire({ ...parts, render: drawn });
  await lines.linesAction("new-tone");
  await submitForm("#new-tone", "#new-tone-input", "Coach");
  assert.ok(lines.phraseToneOrder().includes("Coach"));
  assert.deepEqual([lines.newToneDraft, drawn.mock.callCount()], [null, 1]);
  shell.wire({ ...parts, render: nothing });
  await lines.linesAction("delete-tone", { dataset: { tone: "Coach" } });
});

test("a report whose time was all away offers no row to click", () => {
  const app = (group, key, label) => ({ group, kind: "app", key, label, seconds: 300 });
  const hint = (...apps) => /Click a row/.test(history.renderAppColumns(apps, 1, "session"));
  assert.equal(hint(app("Away", "code", "Code")), false);
  assert.equal(hint(app("Away", "code", "Code"), app("Work", "code", "Code")), true);
});

test("Share names a past week and month as past", async () => {
  const thisWeek = thisMondayKey();
  const notes = async (day) => {
    backend.get_history_week = ({ weekStart }) => ({ week_start: weekStart, oldest_day: "2024-01-01", sessions: [] });
    backend.get_week_recap = ({ start }) => ({ ...week, start, session_count: 0 });
    backend.get_month_recap = ({ start }) => ({ start, session_count: 0 });
    await history.historyAction("pick-week", { dataset: { day } });
    await history.historyAction("open-share");
    const html = history.renderModalLayer();
    await history.historyAction("close-share");
    return [...html.matchAll(/share-note">([^<]*)</g)].map((note) => note[1]);
  };
  try {
    assert.equal((await notes(thisWeek))[0], "No sessions this week");
    assert.deepEqual(await notes(addDaysKey(thisWeek, -77)), ["No sessions that week", "No sessions that month"]);
  } finally {
    await history.historyAction("pick-week", { dataset: { day: thisWeek } });
  }
});

test("a report says every minute was on the distractions list only when it was", () => {
  const app = (group, key) => ({ group, kind: "app", key, label: key, seconds: 300 });
  const says = (...apps) => /Every minute was on something/.test(history.renderAppColumns(apps, 1, "session"));
  assert.equal(says(app("Distractions", "steam")), true);
  assert.equal(says(app("Distractions", "steam"), app("Away", "code")), false);
  assert.equal(says(app("Distractions", "phone")), false);
});

test("a deleted session's number given to the next one doesn't hide its report at launch", async (t) => {
  const kept = { "review.lastOffered": "12" };
  t.mock.method(localStorage, "getItem", (key) => kept[key] ?? null);
  t.mock.method(localStorage, "setItem", (key, value) => (kept[key] = value));
  backend.delete_session = nothing;
  backend.get_history = () => [];
  const remove = async (id) => {
    history.setHistoryConfirm({ kind: "delete-session", id });
    await history.historyAction("confirm-history");
    return kept["review.lastOffered"];
  };
  // An older one's number isn't given out again, and the newest stays offered.
  assert.equal(await remove(5), "12");
  assert.equal(await remove(12), "11");
});

test("a save that finishes leaves another app's popup open", async () => {
  const popup = (key) => ({ kind: "app", key, label: key, name: key, address: key, distraction: false, wasDistraction: true, sessionIds: [7], listable: true, allowed: false, error: "" });
  let finish;
  backend.get_rules = () => [];
  backend.update_rules = ({ rules: list }) => list;
  backend.reclassify_session_app = () => new Promise((done) => (finish = () => done({ id: 7 })));
  history.setAppEdit(popup("code"));
  const saving = history.saveAppEdit();
  await new Promise((done) => setImmediate(done));
  const second = popup("slack");
  history.setAppEdit(second);
  finish();
  await saving;
  assert.equal(history.appEdit, second);
  history.setAppEdit(null);
});

test("the GPU note goes when Run on GPU is tried again", async () => {
  backend.start_webcam_preview = nothing;
  backend.stop_webcam_preview = nothing;
  backend.update_settings = ({ update }) => ({ ...state.settings, ...update });
  Object.assign(state.settings, { webcam_enabled: true, webcam_gpu: true });
  const noted = () => !/id="webcam-gpu-note"[^>]* hidden/.test(webcam.renderWebcamSettings());
  const failed = { error: "GPU mode: DmlExecutionProvider could not start", jpeg: "", face_in_frame: false, phone_in_frame: false, detected: true };
  await webcam.webcamAction("open-webcam-settings");
  webcam.applyWebcamFrame(failed);
  await wait(1);
  assert.equal(noted(), true);
  await webcam.setWebcamGpu(false);
  await webcam.setWebcamGpu(true);
  assert.equal(noted(), false);
  dom.showFeedback("");
  webcam.applyWebcamFrame(failed);
  await wait(1);
  assert.deepEqual([noted(), toast().problem], [true, true]);
  await webcam.stopWebcamPreview();
});

test("Share your week is offered to someone with many sessions a day too", async () => {
  const { getItem } = localStorage;
  localStorage.getItem = (key) => (["tip.voice", "tip.webcam"].includes(key) ? "1" : null);
  const today = new Date();
  // The newest sessions are all this list has: twenty, so five days of four.
  const recent = Array.from({ length: 20 }, (_, index) => ({ ...row(20 - index), started_at: new Date(today.getTime() - Math.floor(index / 4) * 86_400_000).toISOString() }));
  const tip = async (firstDay) => {
    backend.get_trends = () => ({ weeks: [], has_earlier: false, daily_focus: [firstDay, 0].map((ago) => ({ date: addDaysKey(dayKey(today), -ago), focus_seconds: 60 })) });
    await trends.refreshTrends();
    return home.homeTip()?.id;
  };
  state.setHistory(recent);
  try {
    assert.equal(await tip(30), "share");
    assert.equal(await tip(5), undefined);
  } finally {
    localStorage.getItem = getItem;
    state.setHistory([]);
  }
});

test("the Session done card stays away when its sound comes late and the user has gone on", async () => {
  slowAudio(5);
  backend["plugin:event|emit"] = nothing;
  const over = lines.phraseBank.filter((phrase) => phrase.tone === "stern" && phrase.moment === "sessionover");
  await voicePage(over.map((phrase, index) => ({ clip_id: `${index}`, phrase_id: phrase.id, text: phrase.text, path: `${phrase.id}.wav` })));
  const ended = { current: null, settings: state.settings, storage_notice: null };
  const picked = state.draft.voiceId;
  state.draft.voiceId = voice.availableVoices().find((option) => option.name === "Elise").id;
  state.setSnapshot(ended);
  const card = async (type, detail = 0) => {
    const playing = session.playSessionOver();
    if (type) mouse.dispatchEvent(Object.assign(new Event(type), { detail }));
    await playing;
    const shown = session.sessionOver !== null;
    session.setSessionOver(null);
    return shown;
  };
  try {
    assert.equal(await card(), true, "nothing pressed meanwhile");
    assert.equal(await card("mousedown", 1), false, "a button pressed");
    assert.equal(await card("keydown"), false, "a key pressed");
    assert.equal(await card("mousedown", 2), true, "the second press of a double click on End session");
  } finally {
    voice.nudgeAudio?.pause();
    await wait(5);
    state.draft.voiceId = picked;
    delete backend["plugin:event|emit"];
  }
});

test("a session begun with the camera still out has its own 30 s before the notice", () => {
  const { webcam_enabled } = state.settings;
  state.settings.webcam_enabled = true;
  mock.timers.enable({ apis: ["Date"], now: 0 });
  // History off: every session's id is 0.
  const down = (elapsed_seconds, change) => {
    mock.timers.tick(1000);
    return webcam.cameraDown({ id: 0, status: "active", elapsed_seconds, camera: { live: false }, ...change });
  };
  /** The second in which the notice comes. */
  const comes = (from = 0) => {
    for (let second = from; second < from + 90; second += 1) if (down(second)) return second;
  };
  try {
    down(0, { camera: { live: true } });
    assert.equal(comes(), 31);
    assert.ok([30, 31].includes(comes()), "the next session, the camera out throughout");
    // As before: a pause and a picture each start the 30 s again.
    down(40, { status: "paused" });
    assert.equal(comes(40), 71);
    down(72, { camera: { live: true } });
    assert.equal(comes(73), 104);
  } finally {
    mock.timers.reset();
    webcam.cameraDown({ status: "paused" });
    state.settings.webcam_enabled = webcam_enabled;
  }
});

test("See how it went never opens another session's report", async () => {
  const asked = [];
  backend.get_session_report = ({ id }) => (asked.push(id), { ...row(id), spans: [], events: [], apps: [] });
  backend.review_candidates = () => [];
  state.setSnapshot({ current: null, settings: state.settings, storage_notice: null });
  state.setHistory([row(7)]);
  const press = async () => {
    session.setSessionOver({ voice: { speaking: false, voice: "Elise", line: "Done.", moment: "sessionover", turn: 1 }, session: null });
    await session.sessionAction("close-session-over");
    assert.equal(session.sessionOver, null);
    return asked.length;
  };
  state.setLastSessionId(8); // it could not be saved, so 7 is still the newest
  assert.equal(await press(), 0);
  state.setHistory([row(8), row(7)]); // saved on a later try
  await press();
  assert.deepEqual(asked, [8]);
  history.setHistoryView("list");
  history.setSessionReport(null);
  state.setHistory([]);
});

test("the distraction form's error goes as soon as the box it is about is typed in", async () => {
  backend.resolve_rule_input = ({ text }) => ({ target: "website", value: text });
  rules.setPermanentRules([]);
  await typeName("");
  const shown = { gone: false, remove: () => (shown.gone = true), closest: () => null, scrollIntoView: nothing };
  const { querySelector } = document;
  document.querySelector = (selector) => (selector === ".rule-editor-error" ? shown : null);
  try {
    for (const id of ["rule-site", "rule-app"]) {
      rules.ruleEditor.error = "Type the website's address, like netflix.com.";
      shown.gone = false;
      rules.ruleEditorInput({ id, value: "netflix.com" });
      assert.deepEqual([rules.ruleEditor.error, shown.gone], ["", true], id);
    }
  } finally {
    document.querySelector = querySelector;
    rules.setRuleEditor(null);
  }
});

test("an app moved to another distraction is named, not shown by its key", async () => {
  rules.setPermanentRules([{ target: "app", value: "ms-teams" }]);
  rules.setRuleNames({});
  state.setAppNames({ "ms-teams": "Microsoft Teams" });
  backend.get_rules = () => rules.permanentRules;
  backend.resolve_app_input = () => ({ target: "app", value: "ms-teams" });
  backend.update_rules = ({ rules: list }) => list;
  backend.set_rule_names = ({ names }) => names;
  await typeName("Work chat");
  rules.ruleEditorInput({ id: "rule-app", value: "Microsoft Teams" });
  await rules.saveRuleForm();
  assert.equal(toast().text, "Microsoft Teams moved from Microsoft Teams to Work chat");
  state.setAppNames({});
  rules.setPermanentRules([]);
  rules.setRuleNames({});
});

test("the start screen's voice notice follows the voice picked there", async () => {
  await voicePage();
  const heard = {};
  const select = { addEventListener: (type, listener) => (heard[type] = listener) };
  const { getElementById } = document;
  const drawn = [];
  const picked = state.draft.voiceId;
  await preflight.preflightAction("open-preflight");
  preflight.bindPreflight({ querySelector: (selector) => (selector === "#preflight-voice" ? select : null), querySelectorAll: () => [] });
  backend.update_settings = ({ update }) => ({ ...state.settings, ...update });
  document.getElementById = (id) => (id === "preflight-layer" ? { set innerHTML(html) { drawn.push(html); } } : null);
  try {
    heard.change({ target: { value: "none" } });
    assert.equal(drawn.length, 1);
    assert.match(drawn[0], /value="none" selected/);
  } finally {
    document.getElementById = getElementById;
    preflight.setPreflightOpen(false);
    state.draft.voiceId = picked;
  }
});

test("each first-run step opens at its top", async () => {
  const panel = { scrollLeft: 0, scrollTop: 64 };
  const { querySelector } = document;
  document.querySelector = (selector) => (selector === ".modal-panel" || selector === ".first-run-panel" ? panel : null);
  firstRun.setFirstRunOpen(true);
  const step = firstRun.currentFirstRunStep();
  try {
    await firstRun.firstRunAction("first-run-next");
    assert.notEqual(firstRun.currentFirstRunStep(), step);
    assert.equal(panel.scrollTop, 0);
    await firstRun.firstRunAction("first-run-back");
  } finally {
    firstRun.setFirstRunOpen(false);
    document.querySelector = querySelector;
  }
});

test("pointing at an unrecorded stretch of the timeline picks no part", () => {
  const runs = [{ from: 0, to: 33 }, { from: 66, to: 90 }].map((run) => ({ ...run, line: "Code", when: "0:00 to 1:00" }));
  const bar = Object.assign(element(), { getBoundingClientRect: () => ({ left: 0, width: 600 }) });
  const wrap = { dataset: { runs: JSON.stringify(runs) }, querySelector: (selector) => (selector === ".timeline-bar" ? bar : element()) };
  globalThis.getComputedStyle = () => ({});
  const at = (x) => (hoverAt({ target: { closest: () => wrap }, clientX: x }), wrap.dataset.pick);
  // Before the left edge is still the first part; the blank middle and end are nobody's.
  assert.deepEqual([100, 300, 450, 580, -4].map(at), ["0", undefined, "1", undefined, "0"]);
  runs[1].to = 100;
  wrap.dataset.runs = JSON.stringify(runs);
  assert.deepEqual([600, 604].map(at), ["1", "1"]);
  delete globalThis.getComputedStyle;
});

test("the timer window calls a renamed site by its new name", async () => {
  const overlay = await import("../src/screens/overlay.ts");
  state.setSiteNames({ "youtube.com": "YouTube" }); // as read before the rename
  const focus = { activity: { kind: "website", key: "youtube.com", label: "Videos" }, distracting: false, markable: true };
  const current = { id: 1, goal: "Read", status: "active", elapsed_seconds: 5, remaining_seconds: 5, duration_seconds: 10, exceptions: [], focus, camera: {}, pomodoro: null, metrics: { nudges: 0 } };
  overlay.setOverlayMoreOpen(true);
  assert.match(overlay.renderOverlay(current), />Add Videos to distractions</);
  overlay.setOverlayMoreOpen(false);
  state.setSiteNames({});
});

test("a week picked in a History left open since Sunday is the week shown", async () => {
  const asked = [];
  backend.get_history_week = ({ weekStart }) => (asked.push(weekStart), { week_start: weekStart, oldest_day: "2026-12-01", sessions: [] });
  backend.get_week_recap = ({ start }) => ({ start, apps: [], buckets: [] });
  backend.get_app_names = () => ({});
  mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 20, 18) });
  const monday = () => mock.timers.setTime(new Date(2026, 11, 21, 9).getTime());
  const sunday = async () => {
    mock.timers.setTime(new Date(2026, 11, 20, 18).getTime());
    await history.historyAction("history-week-today");
  };
  try {
    await sunday();
    monday();
    await history.historyAction("pick-week", { dataset: { day: "2026-12-16" } });
    assert.equal(asked.at(-1), "2026-12-14");
    // The same with the arrows, from the week before.
    await sunday();
    await history.historyAction("history-week-prev");
    monday();
    await history.historyAction("history-week-next");
    assert.equal(asked.at(-1), "2026-12-14");
    // Left alone, it still moves on to the new week.
    await sunday();
    monday();
    await history.refreshHistoryWeek(false);
    assert.equal(asked.at(-1), "2026-12-21");
  } finally {
    mock.timers.reset();
  }
});

test("the card comes back with the next reminder when Back to my task didn't take you back", async () => {
  const overlay = await import("../src/screens/overlay.ts");
  const activity = { kind: "website", key: "youtube.com", label: "YouTube" };
  const on = (nudges, more = {}) => {
    const current = {
      id: 1, goal: "Read", status: "active", strictness: "normal", elapsed_seconds: 5, duration_seconds: 900, remaining_seconds: 895, snoozed_until_seconds: null,
      exceptions: [], pomodoro: null, metrics: { focused_seconds: 5, phone_seconds: 0, nudges }, camera: { live: true, phone: false, phone_distracted: false },
      focus: { activity, interrupt: true, distracting: true, markable: true, state: "distracted", should_nudge: false, matched_rule: { target: "website", value: "youtube.com" } }, ...more,
    };
    state.setSnapshot({ current, settings: state.settings, storage_notice: null });
    overlay.renderOverlay(current);
    return overlay.distractionIsActive();
  };
  assert.equal(on(1), true);
  await overlay.overlayAction("dismiss-distraction");
  assert.equal(on(1), false, "dismissed until the next reminder");
  assert.equal(on(2), true, "still on YouTube at the next reminder");
  await overlay.overlayAction("dismiss-distraction");
  const phone = { camera: { live: true, phone: true, phone_distracted: true } };
  assert.equal(on(3, phone), true);
  await overlay.overlayAction("dismiss-distraction");
  assert.equal(on(3, phone), false);
  assert.equal(on(4, phone), true, "the phone is still out at the next reminder");
  state.setSnapshot({ current: null, settings: state.settings, storage_notice: null });
});

test("the card comes back when Allow once is refused, and allows what it was for", async () => {
  const overlay = await import("../src/screens/overlay.ts");
  const show = (key, label, interrupt) => {
    const current = {
      id: 1, goal: "Read", status: "active", strictness: "normal", elapsed_seconds: 5, duration_seconds: 900, remaining_seconds: 895, snoozed_until_seconds: null,
      exceptions: [], pomodoro: null, metrics: { focused_seconds: 5, phone_seconds: 0, nudges: 9 }, camera: { live: true, phone: false, phone_distracted: false },
      focus: { activity: { kind: "website", key, label }, interrupt, distracting: interrupt, markable: true, state: interrupt ? "distracted" : "suspicious", should_nudge: false, matched_rule: { target: "website", value: key } },
    };
    state.setSnapshot({ current, settings: state.settings, storage_notice: null });
    return overlay.renderOverlay(current);
  };
  const asked = [];
  let refused = true;
  backend.allow_current_for_session = ({ rule }) => {
    asked.push(rule.value);
    if (refused) throw "No session is running.";
    return state.snapshot;
  };
  show("reddit.com", "Reddit", true);
  // Another window is in front by now: the card is still about Reddit.
  show("example.com", "Example", false);
  await overlay.overlayAction("allow-session");
  assert.equal(state.lastError, "Couldn't allow Reddit. Reminders will continue.");
  assert.equal(overlay.distractionIsActive(), true);
  assert.match(show("example.com", "Example", false), /You opened Reddit\./);
  refused = false;
  await overlay.overlayAction("allow-session");
  assert.deepEqual([asked, overlay.distractionIsActive(), toast().text], [["reddit.com", "reddit.com"], false, "Reddit is allowed for this session"]);
  delete backend.allow_current_for_session;
  state.setLastError("");
  state.setSnapshot({ current: null, settings: state.settings, storage_notice: null });
});

test("a session's headline and its colour say the same thing", () => {
  const base = {
    id: 1, goal: "Read", status: "active", strictness: "normal", elapsed_seconds: 5, duration_seconds: 900, remaining_seconds: 895, snoozed_until_seconds: null,
    exceptions: [], focus: null, pomodoro: null, supervisor_in_front: false, unreadable_browser: null, metrics: { focused_seconds: 5, phone_seconds: 0, nudges: 0 }, camera: { live: false, phone: false, phone_distracted: false },
  };
  const at = (state) => ({ focus: { state, activity: { kind: "app", key: "code", label: "Code" } } });
  const plan = (phase) => ({ pomodoro: { round: 1, rounds: 4, phase, work_seconds: 1500, break_seconds: 300, phase_remaining_seconds: 9, rounds_focused_seconds: [], moments: 1 } });
  const looks = (more) => {
    const [, colour, title] = session.renderSession({ ...base, ...more }).match(/active-state-card (state-\w+)[^]*?<h2 aria-live="polite">([^<]*)</);
    return [title, colour];
  };
  const seen = [
    {}, at("focused"), at("suspicious"), at("distracted"), at("idle"), { ...at("distracted"), supervisor_in_front: true }, { ...at("idle"), supervisor_in_front: true },
    { ...at("focused"), camera: { live: true, phone: true, phone_distracted: false } }, { ...at("focused"), camera: { live: true, phone: true, phone_distracted: true } },
    { ...at("focused"), status: "paused" }, { ...plan("break"), status: "paused" }, { ...plan("break_over"), status: "paused" }, { ...plan("work"), ...at("focused") }, { ...at("focused"), status: "snoozed" },
  ].map(looks);
  assert.deepEqual(seen, [
    ["Watching", "state-waiting"], ["On task", "state-focused"], ["Distraction open", "state-suspicious"], ["Distracted", "state-distracted"], ["Away", "state-idle"], ["On task", "state-focused"], ["Away", "state-idle"],
    ["Phone or watch in view", "state-suspicious"], ["Phone or watch out", "state-distracted"],
    ["Paused", "state-paused"], ["Break", "state-break"], ["Break over", "state-break"], ["On task", "state-focused"], ["On task", "state-focused"],
  ]);
});

test("the distraction added, and the toast, are what the button named", async () => {
  const front = (kind, key, label, markable) => ({ current: { id: 1, focus: { activity: { kind, key, label }, markable, distracting: false } }, settings: state.settings, storage_notice: null });
  state.setSnapshot(front("website", "youtube.com", "YouTube", true));
  let sent;
  // The answer comes with a New Tab in front.
  backend.flag_current_distracting = (args) => {
    sent = args;
    state.setSnapshot(front("app", "chrome", "Google Chrome", false));
    return state.snapshot;
  };
  await session.sessionAction("mark-distracting");
  assert.deepEqual([sent, toast()], [{ rule: { target: "website", value: "youtube.com" } }, { text: "YouTube added to distractions", problem: false }]);
  state.setSnapshot({ current: null, settings: state.settings, storage_notice: null });
});

test("a save that is refused says so where the user is, and keeps what was typed", async () => {
  await voicePage();
  const refuse = () => {
    throw "The disk is full.";
  };
  Object.assign(backend, {
    get_rules: () => [], resolve_app_input: ({ text }) => ({ target: "app", value: text }), update_rules: refuse, check_app_update: refuse,
    open_problem_form: refuse, update_phrase_library: refuse, update_settings: refuse, start_voice_model_download: refuse, app_version: () => "1.0.0", system_line: () => "Windows",
  });
  const red = async (act) => {
    dom.showFeedback("");
    await act();
    return toast().problem ? toast().text : "";
  };
  await typeName("Steam");
  await rules.saveRuleForm();
  const editor = [rules.ruleEditor?.name, rules.ruleEditor?.error];
  rules.setPermanentRules([{ target: "app", value: "Steam" }]);
  await rules.handleRuleAction({ dataset: { ruleAction: "edit", ruleIndex: "0" } });
  await rules.handleRuleAction({ dataset: { ruleAction: "delete" } });
  lines.setPhraseEditor({ phraseId: null, tone: "stern", moment: "nudge", text: "Back to it." });
  assert.deepEqual(
    {
      editor,
      deleting: await red(() => rules.handleRuleAction({ dataset: { ruleAction: "delete" } })),
      updates: await red(() => settingsPage.settingsAction("check-app-update")),
      problemForm: await red(() => settingsPage.settingsAction("report-problem")),
      line: [await red(() => lines.linesAction("save-line")), lines.phraseEditor?.text],
      voice: await red(() => voice.updateSelectedVoice("none")),
      engine: await red(() => voice.voiceAction("download-model-pack")),
    },
    {
      editor: ["Steam", "The disk is full."],
      deleting: "The disk is full.",
      updates: "The disk is full.",
      problemForm: "The disk is full.",
      line: ["The disk is full.", "Back to it."],
      voice: "The disk is full.",
      engine: "The disk is full.",
    },
  );
  assert.deepEqual(rules.permanentRules, [{ target: "app", value: "Steam" }], "the distraction is still there");
  lines.setPhraseEditor(null);
});

test("a distraction whose name is refused keeps its editor, and Save again finishes it", async () => {
  rules.setPermanentRules([]);
  rules.setRuleNames({});
  backend.resolve_app_input = ({ text }) => ({ target: "app", value: text });
  backend.get_rules = () => [];
  backend.update_rules = ({ rules: list }) => list;
  backend.set_rule_names = () => {
    throw "The disk is full.";
  };
  await typeName("Steam");
  rules.ruleEditorInput({ id: "rule-app", value: "steamwebhelper" });
  await rules.saveRuleForm();
  assert.deepEqual([rules.ruleEditor?.name, rules.ruleEditor?.error], ["Steam", "The disk is full."]);
  backend.set_rule_names = ({ names }) => names;
  dom.showFeedback("");
  await rules.savePendingRule(); // as Start focus session does; Save is the same
  assert.equal(rules.ruleEditor, null);
  assert.deepEqual(rules.distractions(), [{ name: "Steam", rules: [{ target: "app", value: "steamwebhelper" }] }]);
  assert.equal(toast().text, "", "nothing moved");
});

test("going on saves the distraction still being typed, and a refused one stays open", async () => {
  const calls = [];
  backend.get_rules = () => [];
  backend.resolve_app_input = ({ text }) => ({ target: "app", value: text });
  backend.set_rule_names = ({ names }) => names;
  backend.start_session = () => (calls.push("start"), { current: null, settings: state.settings, storage_notice: null });
  const ways = {
    "Start focus session": {
      open: async () => {
        await preflight.preflightAction("open-preflight");
        state.draft.goal = "Read";
      },
      go: () => preflight.preflightAction("confirm-start-session"),
      left: () => !preflight.preflightOpen && calls.at(-1) === "start",
    },
    Done: {
      open: async () => {
        state.setSnapshot({ current: { id: 1 }, settings: state.settings, storage_notice: null });
        await session.sessionAction("open-session-rules");
        state.setSnapshot({ current: null, settings: state.settings, storage_notice: null });
      },
      go: () => session.sessionAction("close-session-rules"),
      left: () => !session.sessionRulesOpen,
    },
    Next: {
      open: () => {
        firstRun.setFirstRunOpen(true);
        firstRun.setFirstRunStep("list");
      },
      go: () => firstRun.firstRunAction("first-run-next"),
      left: () => firstRun.currentFirstRunStep() === "catch",
    },
    Back: {
      open: () => {
        firstRun.setFirstRunOpen(true);
        firstRun.setFirstRunStep("list");
      },
      go: () => firstRun.firstRunAction("first-run-back"),
      left: () => firstRun.currentFirstRunStep() === "voice",
    },
  };
  for (const [name, { open, go, left }] of Object.entries(ways)) {
    rules.setPermanentRules([]);
    calls.length = 0;
    backend.update_rules = () => {
      throw "The disk is full.";
    };
    await open();
    await typeName("Steam");
    await go();
    assert.deepEqual([left(), rules.ruleEditor?.name, rules.ruleEditor?.error], [false, "Steam", "The disk is full."], `${name}, refused`);
    backend.update_rules = ({ rules: list }) => (calls.push(list.map((rule) => rule.value).join()), list);
    // Pressed twice, it goes on once.
    await Promise.all([go(), go()]);
    assert.deepEqual([left(), rules.ruleEditor, calls], [true, null, name === "Start focus session" ? ["Steam", "start"] : ["Steam"]], `${name}, saved`);
    calls.length = 0;
    await open();
    await typeName("Steam", "");
    await go();
    assert.deepEqual([left(), rules.ruleEditor, calls.includes("Steam")], [true, null, false], `${name}, empty`);
    await open();
    await rules.handleRuleAction({ dataset: { ruleAction: "edit", ruleIndex: "0" } });
    await go();
    assert.deepEqual([left(), rules.ruleEditor, calls.includes("Steam")], [true, null, false], `${name}, untouched`);
    firstRun.setFirstRunOpen(false);
  }
});

test("the engine popup names the size on disk once all of it is counted", async () => {
  await voicePage();
  const popup = async (program) => {
    backend.get_voice_backend_status = () => ({
      model: { installed: true, installed_bytes: 1941911750 },
      runtime: { installed: true, installed_bytes: program },
      system: { has_enough_ram: true },
      profiles: [],
    });
    await voice.refreshVoiceStatus(false);
    const before = state.settingsView;
    state.setActiveTab("settings");
    state.setSettingsView("voice");
    await voice.voiceAction("open-model-info");
    const html = voice.renderVoiceDialogs();
    await voice.voiceAction("close-model-info");
    state.setSettingsView(before);
    return html;
  };
  const counting = await popup(null);
  assert.match(counting, /Installed/);
  assert.doesNotMatch(counting, /on disk/);
  assert.match(await popup(930169481), /Takes up 2\.7 GB on disk/);
});

test("Generate comes back once memory is freed, while the Voice page is open", async () => {
  const drawn = mock.fn();
  const parts = { applySnapshot: nothing, bindEvents: nothing, editorIsOpen: () => false, refreshSnapshotNow: nothing, runAction: nothing };
  let reads = 0;
  let enough = false;
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  await voicePage();
  const status = backend.get_voice_backend_status();
  backend.get_voice_backend_status = () => ((reads += 1), { ...status, system: { has_enough_ram: enough, available_ram_bytes: enough ? 6e9 : 1e9, min_free_ram_bytes: 3e9 } });
  const canGenerate = () => !/data-action="generate-missing" disabled/.test(lines.renderVoiceLinesArea());
  const wait = async () => {
    mock.timers.tick(5000);
    await new Promise((done) => setImmediate(done));
  };
  mock.timers.enable({ apis: ["setTimeout"] });
  shell.wire({ ...parts, render: drawn });
  try {
    await voice.refreshVoiceStatus();
    assert.equal(canGenerate(), false);
    await wait();
    drawn.mock.resetCalls();
    enough = true; // another app was closed
    await wait();
    assert.deepEqual([canGenerate(), drawn.mock.callCount()], [true, 1]);
    // With enough there is nothing to wait for, and nothing is read for a page that isn't open.
    reads = 0;
    await wait();
    assert.equal(reads, 0);
    enough = false;
    await voice.refreshVoiceStatus();
    state.setSettingsView("home");
    reads = 0;
    await wait();
    await wait();
    assert.equal(reads, 0);
  } finally {
    mock.timers.reset();
    shell.wire({ ...parts, render: nothing });
  }
});

test("a line that failed doesn't hide the popup of what comes after it", async () => {
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  await voicePage();
  const line = lines.phraseBank.find((phrase) => phrase.tone === "stern");
  backend.generate_voice_clips = () => {
    throw "The voice engine stopped.";
  };
  await lines.linesAction("generate-clip", { dataset: { phraseId: line.id } });
  assert.equal(lines.clipQueue?.phase, "error");
  backend.start_voice_model_download = () => ({ phase: "checking", downloaded_bytes: 0, total_bytes: 9, model: { installed: true }, runtime: { installed: true } });
  await voice.voiceAction("download-model-pack");
  assert.equal(voice.voiceBusy, "download-model");
  assert.match(voice.renderVoiceDialogs(), /Checking installed files/);
  voice.dismissDownloadModal();
  lines.clearFailedQueue();
  state.setSettingsView("home");
});

test("a damaged voice engine says so until it is whole again", async () => {
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  await voicePage();
  const status = backend.get_voice_backend_status();
  const engine = (installed, memory = true) => {
    backend.get_voice_backend_status = () => ({ ...status, model: { installed }, runtime: { installed: true }, system: { has_enough_ram: memory } });
  };
  const line = lines.phraseBank.find((phrase) => phrase.tone === "stern");
  // The engine finds the damage while it makes a line, and the app deletes the file.
  const fail = async (reason, installed) => {
    engine(true);
    await voice.refreshVoiceStatus(false);
    backend.generate_voice_clips = () => {
      engine(installed);
      throw reason;
    };
    await lines.linesAction("generate-clip", { dataset: { phraseId: line.id } });
  };
  const draw = async () => {
    await voice.refreshVoiceStatus(false);
    const html = lines.renderVoiceLinesArea();
    return [html.match(/role="(?:alert|status)"[^>]*>([^<]*)</)[1], />Failed</.test(html)];
  };
  const damaged = readFileSync(new URL("../src-tauri/src/voice.rs", import.meta.url), "utf8").match(/ENGINE_DAMAGED: &str\s*=\s*"([^"]+)"/)[1];
  const other = "The voice engine could not make this line. Try Generate again.";

  await fail(damaged, false);
  assert.deepEqual(await draw(), [`Last line failed: ${damaged}`, true]);
  engine(false, false);
  assert.deepEqual(await draw(), ["Download the voice engine and free up some memory first.", true]);
  engine(true);
  const [hint, failed] = await draw();
  assert.match(hint, /^The first line takes/);
  assert.equal(failed, false);

  await fail(other, true);
  assert.deepEqual(await draw(), [`Last line failed: ${other}`, true]);
  engine(false); // the user deletes the engine
  assert.deepEqual(await draw(), ["Download the voice engine first.", true]);
  engine(true); // and downloads it again
  assert.deepEqual(await draw(), [`Last line failed: ${other}`, true]);
  lines.clearFailedQueue();
  state.setSettingsView("home");
});

test("a voice engine download that fails part-way says why", async () => {
  await voicePage();
  const download = { phase: "downloading", downloaded_bytes: 1, total_bytes: 9, eta_seconds: null, message: "", up_to_date: false, check_failed: false, model: { installed: false }, runtime: { installed: false } };
  const fail = async (answer) => {
    dom.showFeedback("");
    backend.start_voice_model_download = () => download;
    backend.get_voice_model_download = answer;
    mock.timers.enable({ apis: ["setTimeout"] });
    try {
      await voice.voiceAction("download-model-pack");
      mock.timers.tick(750);
      await new Promise((done) => setImmediate(() => setImmediate(done)));
    } finally {
      mock.timers.reset();
    }
    return [toast(), voice.voiceError];
  };
  const said = (text) => [{ text, problem: true }, text];
  assert.deepEqual(await fail(() => ({ ...download, phase: "error", message: "The connection was lost." })), said("The connection was lost."));
  assert.deepEqual(await fail(() => { throw "Restart Supervisor."; }), said("Restart Supervisor."));
});

test("a report that can't be opened says so", async () => {
  backend.get_trends = () => ({ weeks: [], has_earlier: false, daily_focus: [] });
  backend.get_session_report = () => {
    throw "This session could not be read.";
  };
  dom.showFeedback("");
  await history.openHistoryReport(1);
  assert.deepEqual(toast(), { text: "This session could not be read.", problem: true });
});

test("the after-session question that can't be read is not taken for nothing to ask", async () => {
  backend.get_session_report = ({ id }) => ({ ...row(id), strictness: "normal", focus_percent: 100, nudge_count: 0, phone_seconds: 0, longest_stretch_seconds: 342, spans: [], events: [], apps: [] });
  const open = async (candidates) => {
    dom.showFeedback("");
    backend.review_candidates = candidates;
    await history.openHistoryReport(1, true);
    return [history.sessionReport?.id, session.sessionReview, toast()];
  };
  const quiet = { text: "", problem: false };
  assert.deepEqual(await open(() => []), [1, null, quiet]);
  const failed = await open(() => {
    throw "database is locked";
  });
  assert.deepEqual(failed, [1, null, { text: "Couldn't check this session for missed distractions.", problem: true }]);
  history.setSessionReport(null);
});

test("macOS doesn't correct a name being typed: only the goal is a sentence", () => {
  const screens = new URL("../src/screens/", import.meta.url);
  const fields = readdirSync(screens).flatMap((file) => readFileSync(new URL(file, screens), "utf8").match(/<input [^\n]*/g) ?? [])
    .filter((field) => !/ type="(range|checkbox|radio)"| id="preflight-goal"/.test(field));
  assert.ok(fields.length >= 10, `${fields.length} fields found`);
  assert.deepEqual(fields.filter((field) => !field.includes(' spellcheck="false"')), []);
});

test("a name being typed after a session is kept by the main button and by another Rename", async () => {
  const item = (key) => ({ key, kind: "website", label: key, name: key, seconds: 600, group: "Work", distraction: false, renaming: false });
  const saved = {};
  Object.assign(backend, {
    review_session: () => [],
    set_site_name: ({ key, name }) => ((saved[key] = name), {}),
    get_history: () => [],
    review_candidates: () => [],
  });
  const review = { id: 1, saving: false, items: [item("github.com"), item("figma.com"), item("notion.so")] };
  session.setSessionReview(review);
  // The popup as drawn: a Rename button per item, and a box for the one being renamed.
  const click = {};
  let typedName = "";
  const page = {
    querySelector: () => null,
    querySelectorAll: (selector) => {
      if (selector === "[data-review-name]") {
        const index = review.items.findIndex(({ renaming }) => renaming);
        return index < 0 ? [] : [{ dataset: { reviewName: String(index) }, value: typedName, addEventListener() {} }];
      }
      return selector === "[data-review-rename]"
        ? review.items.map((_, index) => ({ dataset: { reviewRename: String(index) }, addEventListener: (type, listener) => (click[index] = listener) }))
        : [];
    },
  };
  const { querySelectorAll } = document;
  document.querySelectorAll = page.querySelectorAll;
  try {
    session.bindSessionReview(page);
    click[0]();
    typedName = "Code";
    click[1]();
    assert.deepEqual(review.items.map(({ name, renaming }) => [name, renaming]), [["Code", false], ["figma.com", true], ["notion.so", false]]);
    typedName = " Design ";
    await session.sessionAction("review-save");
    assert.deepEqual(saved, { "github.com": "Code", "figma.com": "Design" });
  } finally {
    document.querySelectorAll = querySelectorAll;
  }
  assert.equal(session.sessionReview, null);
  history.setSessionReport(null);
});

test("a second click where Delete was lands on Keep it", async () => {
  rules.setPermanentRules([{ target: "app", value: "Steam" }]);
  await rules.handleRuleAction({ dataset: { ruleAction: "edit", ruleIndex: "0" } });
  // The buttons sit against the right edge, so a button's place is its count from there.
  const fromRight = (action) => {
    const buttons = [...rules.renderRuleEditor(rules.ruleEditor).matchAll(/data-rule-action="(delete|keep|cancel)"/g)].map((match) => match[1]);
    return buttons.length - buttons.indexOf(action);
  };
  const place = fromRight("delete");
  await rules.handleRuleAction({ dataset: { ruleAction: "delete" } });
  assert.equal(fromRight("keep"), place);
  rules.setRuleEditor(null);
});

test("a voice without Phone down lines is said to play a back to work line then, as it does", async () => {
  await voicePage();
  const clips = (...moments) =>
    lines.phraseBank
      .filter((phrase) => phrase.tone === "stern" && moments.includes(phrase.moment ?? "nudge"))
      .map((phrase, index) => ({ clip_id: `${index}`, phrase_id: phrase.id, text: phrase.text, path: `${phrase.id}.wav` }));
  const notice = async (...moments) => {
    const mom = { profile_id: "mom", display_name: "Mom", profile_dir: "", reference_path: "r.wav", tone: "stern", clips: clips(...moments) };
    backend.get_voice_backend_status = () => ({ model: { installed: true }, runtime: { installed: true }, system: { has_enough_ram: true }, profiles: [mom] });
    await voice.refreshVoiceStatus(false);
    const own = voice.availableVoices().find((option) => option.name === "Mom");
    state.draft.voiceId = own.id;
    try {
      return [voice.renderVoiceGapNotice(own, "start").match(/<span>(.*?)<\/span>/)?.[1], voice.selectedNudgeClip(1, true) !== null];
    } finally {
      state.draft.voiceId = "starter-female";
    }
  };
  assert.deepEqual(await notice("nudge", "roundover", "sessionover"), ["Mom has no lines for Phone down, so Mom says a back to work line then. Generate them to hear those instead.", true]);
  assert.deepEqual(await notice("nudge", "phone", "sessionover"), ["Mom has no lines for Take a break, so Mom stays silent at those moments. Generate them to hear Mom there.", true]);
  assert.match((await notice("nudge"))[0], /says a back to work line for Phone down and stays silent at the rest\./);
  assert.deepEqual(await notice("nudge", "phone", "roundover", "sessionover"), [undefined, true]);
});

test("the Voice page says when memory can't be read, and when no closing of apps will help", async () => {
  const before = state.settingsView;
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  const popups = async (system, installed = true) => {
    backend.get_voice_backend_status = () => ({ model: { installed, required_bytes: 2e9 }, runtime: { installed }, system, profiles: [] });
    await voice.refreshVoiceStatus(false);
    const open = async (name) => {
      await voice.voiceAction(`open-${name}`);
      const html = voice.renderVoiceDialogs();
      await voice.voiceAction(`close-${name}`);
      return html;
    };
    return { engine: await open("model-info"), memory: await open("memory-info"), stop: voice.clipGenerateLockTitle(voice.availableVoices()[1]) };
  };
  const unread = await popups({ has_enough_ram: null, available_ram_bytes: null, too_small: false });
  assert.match(unread.memory, /Free memory unknown/);
  assert.match(unread.memory, /couldn.+t be measured/);
  assert.doesNotMatch(unread.memory, /Plenty|Enough/);
  const small = /takes a computer with 8 GB of memory/;
  const little = await popups({ has_enough_ram: false, available_ram_bytes: 3e9, total_ram_bytes: 4e9, too_small: true }, false);
  assert.match(little.engine, small, "said before the download");
  assert.match(little.memory, small);
  assert.match(little.stop, small);
  assert.doesNotMatch(little.memory, /Close other apps/);
  const enough = await popups({ has_enough_ram: true, available_ram_bytes: 9e9, total_ram_bytes: 16e9, too_small: false }, false);
  assert.match(enough.memory, /Enough memory/);
  assert.doesNotMatch(enough.engine, small);
  state.setSettingsView(before);
});

test("Home's webcam tip says the webcam is on only when it is", async () => {
  const kept = [];
  localStorage.setItem = (key) => kept.push(key);
  state.settings.webcam_enabled = false;
  try {
    dom.showFeedback("");
    backend.update_settings = () => {
      throw "That couldn't be saved because the disk is full.";
    };
    await home.homeAction("tip-webcam");
    assert.deepEqual([toast(), kept], [{ text: "That couldn't be saved because the disk is full.", problem: true }, []]);
    backend.update_settings = ({ update }) => ({ ...state.settings, ...update });
    await home.homeAction("tip-webcam");
    assert.deepEqual([toast(), kept], [{ text: "Webcam on. Change it in Settings › Webcam", problem: false }, ["tip.webcam"]]);
  } finally {
    localStorage.setItem = () => {};
    state.settings.webcam_enabled = false;
  }
});

test("Report a problem names the last error notice, a voice error too, after it is gone", async () => {
  let url = "";
  Object.assign(backend, { system_line: () => "Windows", open_problem_form: (sent) => (url = sent.url) });
  const said = async () => {
    await settingsPage.settingsAction("report-problem");
    return decodeURIComponent(url).match(/Last error notice: (.*)/)[1];
  };
  backend.get_voice_backend_status = () => {
    throw "The voices could not be read from C:\\Users\\someone\\voices.";
  };
  await voice.refreshVoiceStatus(false);
  assert.equal(await said(), "The voices could not be read from <path>");
  await voicePage(); // read again: the notice goes
  assert.equal(voice.voiceError, "");
  assert.equal(await said(), "The voices could not be read from <path>");
  state.setLastError("The week could not be read.");
  state.clearLastError();
  assert.equal(await said(), "The week could not be read.");
});

/** The voice engine's popup for an engine and a computer like these: which of its buttons can be pressed. */
async function enginePopup({ installed = false, on_disk = installed, too_small = false }) {
  const before = state.settingsView;
  state.setActiveTab("settings");
  state.setSettingsView("voice");
  voice.dismissDownloadModal(); // no download left over from another test
  backend.get_voice_backend_status = () => ({ model: { installed, on_disk, required_bytes: 2e9 }, runtime: { installed }, system: { has_enough_ram: !too_small, too_small }, profiles: [] });
  await voice.refreshVoiceStatus(false);
  await voice.voiceAction("open-model-info");
  const html = voice.renderVoiceDialogs();
  await voice.voiceAction("close-model-info");
  state.setSettingsView(before);
  const usable = (action) => {
    const button = html.match(new RegExp(`<button[^>]*data-action="${action}"[^>]*>`))?.[0];
    return button ? !/ disabled/.test(button) : null;
  };
  return { delete: usable("ask-delete-model"), download: usable("download-model-pack") };
}

test("the parts a canceled download leaves can be deleted", async () => {
  assert.deepEqual(await enginePopup({}), { delete: null, download: true }, "nothing there, nothing to delete");
  assert.deepEqual(await enginePopup({ on_disk: true }), { delete: true, download: true });
  assert.deepEqual(await enginePopup({ installed: true }), { delete: true, download: true });
});

test("a delete that is refused says so over its popup, not only at the top of the page", async () => {
  await enginePopup({ installed: true });
  const refused = "A download is running. Cancel it first.";
  backend.delete_voice_cloning_model = () => Promise.reject(refused);
  dom.showFeedback("");
  await voice.voiceAction("delete-model-files");
  assert.deepEqual([toast(), voice.voiceError], [{ text: refused, problem: true }, refused]);
  voice.setVoiceError("");
});

test("a computer with too little memory isn't sent to download the voice engine", async () => {
  assert.deepEqual(await enginePopup({ too_small: true }), { delete: null, download: false });
  assert.deepEqual(await enginePopup({ too_small: true, on_disk: true }), { delete: true, download: false });
  assert.deepEqual(await enginePopup({ too_small: true, installed: true }), { delete: true, download: true }, "an engine that is there can be checked and deleted");
  await enginePopup({ too_small: true });
  dom.showFeedback("");
  await voice.voiceAction("record-voice");
  assert.deepEqual([toast().text, voice.recordingOpen], ["Generating lines takes a computer with 8 GB of memory.", false]);
  await enginePopup({});
  await voice.voiceAction("record-voice");
  assert.equal(toast().text, "Download the voice engine first");
});
