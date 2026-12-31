// A suspect from reading, not a proven Mac bug: the main window starts hidden and shows once its
// page says it drew. WebKit has no element timing, so the page waits for an animation frame, and
// a hidden WebKit window was once measured to run none. Red here means the page never asks to be
// shown and the launch waits for the 3 s fallback in lib.rs.
//   node --experimental-strip-types --test scripts/mac-drive/hidden-launch.test.mjs
// Not part of `npm run check` while it is red. FRAMES=1 is the control: with frames it passes.
import { test } from "node:test";
import assert from "node:assert/strict";
import { backend } from "../load-screens.mjs";

const settings = { default_strictness: "normal", voice_profile: "none", status_window_enabled: true, status_window_on_top: true, webcam_gpu: false, webcam_enabled: false, webcam_camera: 0 };
let painted = 0;
Object.assign(backend, {
  window_painted: () => { painted += 1; },
  get_session_snapshot: () => ({ current: null, settings, storage_notice: null }),
  get_history: () => [],
  get_rules: () => [],
  get_rule_names: () => ({}),
  get_site_names: () => ({}),
  get_app_names: () => ({}),
  get_phrase_library: () => ({ custom_tones: [], hidden_phrases: [], custom_phrases: [], phrase_overrides: [] }),
  get_trends: () => ({ weeks: [], has_earlier: false, daily_focus: [] }),
  get_history_week: ({ weekStart }) => ({ week_start: weekStart, oldest_day: weekStart, sessions: [] }),
  review_candidates: () => [],
  "plugin:event|listen": () => 0,
});
if (!process.env.FRAMES) {
  globalThis.requestAnimationFrame = () => 0;
}

test("a hidden window without animation frames still asks to be shown", async () => {
  assert.ok(!PerformanceObserver.supportedEntryTypes.includes("element"), "this stand-in must lack element timing, as WebKit does");
  await import("../../src/main.ts");
  await new Promise((done) => { const keep = setInterval(() => {}, 100); setTimeout(() => { clearInterval(keep); done(); }, 1000).ref(); });
  assert.ok(painted > 0, "a second after its data was in, the page had not asked to be shown");
});
