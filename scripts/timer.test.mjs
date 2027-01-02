// The timer window's own page, on main.ts itself: one session after another, with and without a
// look at the app in between. The page and the backend are stand-ins (load-screens.mjs).
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { setTimeout as wait } from "node:timers/promises";
import assert from "node:assert/strict";
import { backend } from "./load-screens.mjs";

globalThis.location.search = "?view=overlay";
const settings = { default_strictness: "normal", voice_profile: "none", status_window_enabled: true, status_window_on_top: true, webcam_gpu: false, webcam_enabled: false, webcam_camera: 0 };
const running = (id, change = {}) => ({
  id, goal: "Read", status: "active", strictness: "normal", elapsed_seconds: 5, duration_seconds: 900, remaining_seconds: 895, snoozed_until_seconds: null,
  exceptions: [], focus: null, camera: { phone: false, phone_distracted: false }, pomodoro: null, metrics: { focused_seconds: 5, nudges: 0 }, ...change,
});
const onVideos = (interrupt) => ({
  focus: { activity: { kind: "app", key: "videos", label: "Videos" }, markable: true, state: "drifting", distracting: true, interrupt, matched_rule: null, should_nudge: false, next_nudge_in_seconds: null },
});
const roundOver = { pomodoro: { round: 1, rounds: 4, work_seconds: 1500, break_seconds: 300, phase: "break", phase_remaining_seconds: 300, rounds_focused_seconds: [1500], moments: 1 } };

/** What the page asked its window for, in order. */
const asked = [];
const handlers = [], pushes = {};
globalThis.__TAURI_INTERNALS__.transformCallback = (handler) => handlers.push(handler) - 1;
let current = null;
Object.assign(backend, {
  get_session_snapshot: () => ({ current, settings, storage_notice: null }),
  set_status_window_size: ({ center }) => {
    asked.push(center ? "card" : "timer");
    return 0;
  },
  cloak_status_window: () => null,
  window_painted: () => null,
  "plugin:event|listen": ({ event, handler }) => {
    pushes[event] = handlers[handler];
    return 0;
  },
});
const main = await import("../src/main.ts");
const overlay = await import("../src/screens/overlay.ts");
const dom = await import("../src/core/dom.ts");
await wait(50);

/** The page's next look at the app. */
async function look(session) {
  current = session;
  await main.refreshSnapshotNow();
  await wait(20);
}
async function wanted(began) {
  asked.length = 0;
  await pushes["session-start"]({ event: "session-start", id: 0, payload: began });
  await wait(20);
}
/** One session ends, which takes the window down, and the next starts before the page looks. */
async function next(session) {
  current = session;
  await wanted(true);
}
/** The timer is turned off in Settings, and on again, in the middle of a session. */
async function offAndOn(looksBetween) {
  if (looksBetween) {
    settings.status_window_enabled = false;
    await look(current);
    settings.status_window_enabled = true;
  }
  await wanted(false);
}

// Without History every session has the id 0.
for (const [history, first, second] of [["History on", 7, 8], ["History off", 0, 0]]) {
  test(`the timer window is asked for again when a session follows another at once, ${history}`, async () => {
    await look(null);
    await look(running(first));
    await next(running(second));
    assert.equal(asked.at(-1), "timer");
  });

  test(`the last session's card doesn't stay for the next one, ${history}`, async () => {
    await look(null);
    await look(running(first, onVideos(true)));
    assert.match(dom.app.innerHTML, /You opened Videos/);
    await next(running(second, onVideos(false)));
    assert.equal(asked.at(-1), "timer");
    assert.doesNotMatch(dom.app.innerHTML, /You opened Videos/);
  });

  test(`a card the last session closed still comes in the next one, ${history}`, async () => {
    await look(null);
    await look(running(first, onVideos(true)));
    await overlay.overlayAction("dismiss-distraction");
    await wait(20);
    await next(running(second, onVideos(true)));
    assert.equal(asked.at(-1), "card");
    assert.match(dom.app.innerHTML, /You opened Videos/);
  });

  test(`More doesn't stay open for the next session, ${history}`, async () => {
    await look(null);
    await look(running(first));
    overlay.setOverlayMoreOpen(true);
    await next(running(second));
    assert.equal(overlay.overlayMoreOpen, false);
    assert.doesNotMatch(dom.app.innerHTML, /overlay-more-body/);
  });

  test(`each session has its own Round 1 done card, ${history}`, async () => {
    for (const id of [first, second]) {
      await look(null);
      await look(running(id));
      await look(running(id, roundOver));
      assert.match(dom.app.innerHTML, /Round 1 done/, `no card in session ${id}`);
      await overlay.overlayAction("dismiss-moment");
      await wait(20);
      assert.doesNotMatch(dom.app.innerHTML, /Round 1 done/);
    }
  });
}

test("a line that begins while the window is still going out of view for its card is there to read", async (t) => {
  const { cloak_status_window } = backend;
  const find = document.querySelector;
  t.after(() => {
    Object.assign(backend, { cloak_status_window });
    document.querySelector = find;
  });
  // The stand-in finds anything: the card's voice row is there only once it is drawn.
  document.querySelector = (what) => (what === ".interrupt-voice" && !dom.app.innerHTML.includes("interrupt-voice") ? null : find(what));
  const says = (news) => pushes["nudge-voice"]({ event: "nudge-voice", id: 0, payload: { voice: "Elise", line: "Back to it.", moment: "nudge", turn: 1, pending: false, speaking: false, ...news } });
  await look(null);
  await look(running(7));
  let outOfView;
  backend.cloak_status_window = () => new Promise((done) => (outOfView = done));
  await says({ pending: true });
  await look(running(7, onVideos(true)));
  await says({ speaking: true });
  outOfView(null);
  await wait(20);
  assert.match(dom.app.innerHTML, /Elise is speaking[^]*Back to it\./);
});

for (const looksBetween of [true, false]) {
  const how = looksBetween ? "" : ", both before the page looks";

  test(`a closed card stays closed when the timer is turned off and on${how}`, async () => {
    await look(null);
    await look(running(7, onVideos(true)));
    await overlay.overlayAction("dismiss-distraction");
    await wait(20);
    await offAndOn(looksBetween);
    assert.equal(asked.at(-1), "timer");
    assert.doesNotMatch(dom.app.innerHTML, /You opened Videos/);
  });

  test(`a closed Round 1 done card stays closed when the timer is turned off and on${how}`, async () => {
    await look(null);
    await look(running(7, roundOver));
    await overlay.overlayAction("dismiss-moment");
    await wait(20);
    await offAndOn(looksBetween);
    assert.equal(asked.at(-1), "timer");
    assert.doesNotMatch(dom.app.innerHTML, /Round 1 done/);
  });
}

const phone = { camera: { phone: true, phone_distracted: true } };
for (const [card, shown] of [["a reminder's card", onVideos(true)], ["a phone's card", phone], ["a Round 1 done card", roundOver]]) {
  const push = async (name, payload = null) => {
    await pushes[name]({ event: name, id: 0, payload });
    await wait(20);
  };
  for (const up of [true, false]) {
    test(`${card} ${up ? "makes way" : "waits"} for the question Quit asks, and comes after Cancel`, async () => {
      await look(null);
      await look(running(7, up ? shown : {}));
      assert.equal(asked.at(-1), up ? "card" : "timer");
      await push("quit-requested");
      assert.equal(asked.at(-1), "timer");
      await look(running(7, shown));
      assert.equal(asked.at(-1), "timer", "over the question");
      // Not under the second press of a double click on Cancel.
      await push("quit-question", false);
      await wait(600);
      assert.equal(asked.at(-1), "timer", "too soon after Cancel");
      await wait(400);
      assert.equal(asked.at(-1), "card");
    });
  }
}

test("a question the session's end took away holds no card back in the next session", async () => {
  await look(null);
  await look(running(7));
  await pushes["quit-requested"]({ event: "quit-requested", id: 0, payload: null });
  await next(running(8, onVideos(true)));
  assert.equal(asked.at(-1), "card");
});

test("a card goes once its distraction is allowed in the main window", async () => {
  const videos = onVideos(true);
  videos.focus.matched_rule = { target: "app", value: "videos" };
  await look(null);
  await look(running(7, videos));
  assert.equal(asked.at(-1), "card");
  await look(running(7, { ...videos, exceptions: [{ target: "app", value: "Music" }] }));
  assert.equal(asked.at(-1), "card", "another one allowed changes nothing");
  // Supervisor is in front, so the last reading still says distracted.
  await look(running(7, { ...videos, exceptions: [{ target: "app", value: "Videos" }] }));
  assert.equal(asked.at(-1), "timer");
  assert.doesNotMatch(dom.app.innerHTML, /You opened Videos/);
});

test("the app says which of the two it is: a session began, or the timer was turned on", () => {
  const rust = readFileSync(new URL("../src-tauri/src/lib.rs", import.meta.url), "utf8");
  const sent = (name) => rust.slice(rust.indexOf(`fn ${name}(`)).match(/emit\(SESSION_START_EVENT, (\w+)\)/)[1];
  assert.deepEqual([sent("start_session"), sent("set_status_window_enabled")], ["began", "false"]);
});
