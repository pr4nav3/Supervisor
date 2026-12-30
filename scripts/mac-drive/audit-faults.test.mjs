// Two faults from the 2026-12-30 code audit whose page side needs no Mac: red before their fix,
// green after. drive.py's history_off shows B12 in the real app. B5 stays here: its dialog opens
// only with the voice engine installed, a gigabyte a hosted Mac would have to download.
//   node --experimental-strip-types --test scripts/mac-drive/audit-faults.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { backend } from "../load-screens.mjs";

const settings = { default_strictness: "normal", voice_profile: "none", status_window_enabled: true, status_window_on_top: true, webcam_gpu: false, webcam_enabled: false, webcam_camera: 0 };
const off = () => { throw new Error("History is off"); };
const recording = (phase) => ({ phase, path: null, bytes: 0, duration_seconds: 0, elapsed_seconds: 0, message: "" });
const asked = [];
let microphoneAllowed;
Object.assign(backend, {
  window_painted: () => {},
  get_session_snapshot: () => ({ current: null, settings, storage_notice: { kind: "off", reason: "the file could not be opened" } }),
  get_history: () => [],
  get_rules: () => [{ target: "website", value: "example.com" }],
  get_rule_names: off, get_site_names: off, get_app_names: off, get_phrase_library: off, get_trends: off, get_history_week: off, review_candidates: off,
  get_capture_access: () => { asked.push("access"); return { platform: "macos", permissions: { accessibility: "missing", screen_recording: "missing" } }; },
  start_voice_recording: () => new Promise((answer) => { microphoneAllowed = () => answer(recording("recording")); }),
  stop_voice_recording: () => { asked.push("stop"); return recording("recorded"); },
  clear_voice_recording: () => { asked.push("clear"); return recording("idle"); },
  get_voice_backend_status: () => ({ model: { installed: true }, runtime: { installed: true }, system: { total_ram_bytes: 16e9, available_ram_bytes: 8e9 }, profiles: [] }),
  "plugin:event|listen": () => 0,
});
const settle = async () => { for (let i = 0; i < 20; i += 1) await new Promise((done) => setImmediate(done)); };
const { runAction } = await import("../../src/main.ts");
const rules = await import("../../src/screens/rules.ts");
const voice = await import("../../src/screens/voice.ts");
await settle();

test("B12: with history off the distractions still show, and Accessibility is still checked", () => {
  assert.equal(rules.permanentRules.length, 1, "the list on the page");
  assert.ok(asked.includes("access"), "Accessibility was never checked");
});

/** Opens the recording dialog and presses the microphone; the answer waits for `microphoneAllowed`. */
async function startRecording() {
  await runAction("record-voice");
  assert.ok(voice.recordingOpen, "the recording dialog did not open");
  void runAction("start-recording");
  await settle();
  assert.ok(microphoneAllowed, "the recording never asked for the microphone");
  asked.length = 0;
}
const stopped = () => asked.includes("stop") || asked.includes("clear");

test("control: a microphone allowed with the dialog still open records", async () => {
  await startRecording();
  microphoneAllowed();
  await settle();
  assert.ok(!stopped(), "a recording with its dialog open was stopped");
  await runAction("close-recording");
  await settle();
  assert.ok(!voice.recordingOpen && stopped(), "closing did not stop it");
});

test("B5: a microphone allowed after the recording dialog closed does not go on recording", async () => {
  microphoneAllowed = undefined;
  await startRecording();
  await runAction("close-recording");
  await settle();
  assert.ok(!voice.recordingOpen, "the dialog did not close");
  asked.length = 0;
  microphoneAllowed();
  await settle();
  assert.ok(stopped(), "the microphone was left on with no dialog open");
});
