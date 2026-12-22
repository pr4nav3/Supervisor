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
