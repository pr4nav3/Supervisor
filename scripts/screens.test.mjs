// What the screens decide, through the pure helpers they call from src/core/format.ts (screens
// themselves import Tauri and the DOM, so they do not load under Node). A fixed zone with
// daylight saving, so the calendar cases fail on any machine, CI's UTC included.
process.env.TZ = "America/New_York";
import { test } from "node:test";
import assert from "node:assert/strict";
import * as f from "../src/core/format.ts";

test("Home's month grid has no extra week in a month where the clocks go back", () => {
  // November 2025: the grid runs Monday 27 Oct to Sunday 30 Nov, across the 2 Nov change.
  const start = f.mondayOf(new Date(2025, 10, 1));
  const last = new Date(2025, 10, 30);
  assert.equal(f.daysBetween(start, last), 34);
  assert.equal(Math.ceil((f.daysBetween(start, last) + 1) / 7) * 7, 35);
  // March 2026 springs forward on the 8th.
  assert.equal(f.daysBetween(new Date(2026, 2, 1), new Date(2026, 2, 31)), 30);
});

test("a muted Pomodoro round ends without its line, though the round's end paused the session", () => {
  assert.equal(f.roundOverMuted({ status: "paused", snoozed_until_seconds: 1200 }), true);
  assert.equal(f.roundOverMuted({ status: "paused", snoozed_until_seconds: null }), false);
  assert.equal(f.roundOverMuted({ status: "active", snoozed_until_seconds: null }), false);
  assert.equal(f.roundOverMuted(null), false);
});

test("a card waits to hear its line only when one plays with it", () => {
  const card = (extra) => ({ status: "active", snoozed_until_seconds: null, focus: { should_nudge: true }, camera: { phone: false }, pomodoro: null, ...extra });
  assert.equal(f.cardLineComing(card(), true, "starter-female"), true);
  assert.equal(f.cardLineComing(card(), true, "none"), false);
  // Back on a distraction inside the reminder cooldown: the card comes, its reminder doesn't.
  assert.equal(f.cardLineComing(card({ focus: { should_nudge: false } }), true, "starter-female"), false);
  assert.equal(f.cardLineComing(card({ focus: null, camera: { phone: true } }), true, "starter-female"), true);
  assert.equal(f.cardLineComing(card({ status: "paused", pomodoro: { phase: "break" } }), false, "starter-female"), true);
  assert.equal(f.cardLineComing(card({ status: "paused", snoozed_until_seconds: 900, pomodoro: { phase: "break" } }), false, "starter-female"), false);
  assert.equal(f.cardLineComing(card({ status: "paused", pomodoro: { phase: "break_over" } }), false, "starter-female"), false);
});

test("Home's daily note turns over at midnight, the night the clocks spring forward too", () => {
  assert.equal(f.dayOfYear(new Date(2026, 0, 1, 12)), 1);
  assert.equal(f.dayOfYear(new Date(2026, 2, 8, 23, 59)), 67); // the 8th lost an hour at 2 am
  assert.equal(f.dayOfYear(new Date(2026, 2, 9, 0, 30)), 68);
  assert.equal(f.dayOfYear(new Date(2026, 11, 31, 23, 59)), 365);
});
