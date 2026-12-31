// The UI's pure logic and its import rules: `npm run check` runs this with Node's own test runner.
// Node runs the TypeScript directly (type stripping), so only modules with no runtime imports
// load here: src/core/format.ts is the dates and numbers every screen uses.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import * as f from "../src/core/format.ts";

// Dates are read in a zone with daylight saving, whatever the machine's (CI runs in UTC, where a
// day is always 24 hours and the DST cases below could not fail). Imports run first, but nothing
// reads the zone until a test does, and Node applies a TZ set at run time from then on.
process.env.TZ = "America/New_York";
if (Intl.DateTimeFormat().resolvedOptions().timeZone !== "America/New_York") {
  throw new Error("TZ was not applied, so the daylight-saving cases would prove nothing");
}

test("day keys survive month and year ends and daylight-saving days", () => {
  for (const key of ["2026-03-08", "2026-03-29", "2026-11-01", "2026-10-25", "2024-02-29"]) {
    assert.equal(f.dayKey(f.parseDayKey(key)), key);
  }
  assert.equal(f.addDaysKey("2026-12-28", 6), "2027-01-03");
  assert.equal(f.addDaysKey("2026-03-07", 2), "2026-03-09");
  assert.equal(f.addDaysKey("2026-10-31", 2), "2026-11-02");
  assert.equal(f.addDaysKey("2026-01-01", -1), "2025-12-31");
});

test("a toast stays about as long as it takes to read", () => {
  assert.equal(f.feedbackDuration("Line saved"), 1400); // 10 characters
  assert.equal(f.feedbackDuration("x".repeat(60)), 4040);
  assert.equal(f.feedbackDuration("x".repeat(150)), 7000);
});

test("a week starts on Monday", () => {
  assert.equal(f.mondayKey("2026-11-12"), "2026-11-09"); // Thursday
  assert.equal(f.mondayKey("2026-11-09"), "2026-11-09"); // Monday
  assert.equal(f.mondayKey("2026-11-15"), "2026-11-09"); // Sunday
  assert.equal(f.mondayKey("2027-01-01"), "2026-12-28");
});

test("months step across years", () => {
  assert.equal(f.monthKey("2026-11-12"), "2026-11-01");
  assert.equal(f.addMonthsKey("2026-12-01", 1), "2027-01-01");
  assert.equal(f.addMonthsKey("2026-01-01", -1), "2025-12-01");
  assert.equal(f.addMonthsKey("2026-01-01", 13), "2027-02-01");
});

test("a week names its months, and both years across New Year", () => {
  assert.equal(f.formatWeekRange("2026-12-28"), "Dec 28, 2026–Jan 3, 2027");
  assert.equal(f.formatWeekRange("2026-11-30"), "Nov 30–Dec 6, 2026");
  assert.equal(f.formatWeekRange("2026-11-09"), "Nov 9–15, 2026");
});

test("durations read the way the screens print them", () => {
  assert.equal(f.formatDuration(65.9), "1:05");
  assert.equal(f.formatDuration(-4), "0:00");
  assert.equal(f.formatHours(30), "<1m");
  assert.equal(f.formatHours(0), "0m");
  assert.equal(f.formatHours(5400), "1h 30m");
  assert.equal(f.formatSpan(13), "13s");
  assert.equal(f.formatSpan(785), "13m 05s");
  assert.equal(f.formatSpan(6000), "1h 40m");
  assert.equal(f.formatHours(3900), "1h 05m");
  assert.equal(f.formatSpan(90.5), "1m 31s"); // a median recovery
  assert.equal(f.formatSpan(120), "2m 00s");
  assert.equal(f.formatMinutes(30), "<1 min");
  assert.equal(f.formatQueueTime(45), "45 s");
  assert.equal(f.formatQueueTime(60), "1 min");
  assert.equal(f.formatQueueTime(75), "1½ min");
  assert.equal(f.formatQueueTime(270), "4½ min");
  assert.equal(f.formatBytes(500), "1 KB");
  assert.equal(f.formatBytes(5 * 1024 ** 2), "5 MB");
  assert.equal(f.formatBytes(2.1 * 1024 ** 3), "2.1 GB");
  assert.equal(f.streakLabel(1), "1 day");
  assert.equal(f.streakLabel(2), "2 days");
});

test("medians and bar heights", () => {
  assert.equal(f.medianOf([]), null);
  assert.equal(f.medianOf([3, 1, 2]), 2);
  assert.equal(f.medianOf([1, 2, 3, 4]), 2);
  assert.equal(f.averageOf([]), null);
  assert.equal(f.smartBarHeight(0, 100, 8), 0);
  assert.equal(f.smartBarHeight(100, 100, 8), 92);
  assert.ok(f.smartBarHeight(1, 1000, 8) >= 8);
  assert.ok(f.smartBarHeight(30, 100, 8) < f.smartBarHeight(60, 100, 8));
});

test("the core never imports a screen, and nothing but main.ts imports main at run time", () => {
  const runtimeImports = (dir) =>
    readdirSync(new URL(dir, import.meta.url))
      .filter((name) => name.endsWith(".ts"))
      .flatMap((name) =>
        // `import x from`, a bare `import "x"` and `export … from`; `import type` and `export type` vanish at build.
        [...readFileSync(new URL(dir + name, import.meta.url), "utf8").matchAll(/^(?:import|export)\s+(?!type\b)(?:[^;"]*?\bfrom\s*)?"([^"]+)"/gm)].map(
          (m) => [dir + name, m[1]],
        ),
      );
  const core = runtimeImports("../src/core/");
  const isMain = (from) => /\/main(\.[jt]s)?$/.test(from);
  assert.deepEqual(core.filter(([, from]) => from.includes("screens/") || isMain(from)), []);
  const screens = runtimeImports("../src/screens/");
  assert.deepEqual(screens.filter(([, from]) => isMain(from)), []);
});

test("the brand eye paints after the page, so its animations leave the page in one layer", () => {
  // Painted before the page, the blinking, gazing eye would lift everything after it into a
  // layer of its own, the size of the page; at launch that layer can miss a frame and show bare
  // grid paper where the cards are.
  const css = readFileSync(new URL("../src/styles/shell.css", import.meta.url), "utf8");
  const eye = css.slice(css.indexOf(".brand-eye {"), css.indexOf("}", css.indexOf(".brand-eye {")));
  assert.match(eye, /position:\s*relative;/);
  assert.match(eye, /z-index:\s*[1-9]/);
});

test("the Quit question is over every other popup, a download's too", () => {
  const read = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
  const raised = readdirSync(new URL("../src/styles/", import.meta.url))
    .flatMap((name) => [...read(`styles/${name}`).matchAll(/([^{}]*backdrop[^{}]*)\{[^}]*z-index/g)])
    .map((rule) => rule[1].trim());
  assert.deepEqual(raised, [".modal-backdrop"]); // so the last drawn is on top
  const main = read("main.ts");
  assert.ok(main.indexOf('id="voice-layer"') < main.indexOf('id="modal-layer"'));
  assert.match(read("screens/history.ts"), /renderQuitConfirm\(\);\r?\n}/);
});

test("a window asks for the session every second only while one runs", () => {
  // Before the first answer there is nothing to go on: keep asking.
  assert.equal(f.pollsSnapshot(null), true);
  // Idle: the timer window waits for the backend's session-start push, as the main window does.
  assert.equal(f.pollsSnapshot({ current: null }), false);
  assert.equal(f.pollsSnapshot({ current: { id: 1 } }), true);
});

test("the timer window reads nothing of its own at launch", () => {
  const main = readFileSync(new URL("../src/main.ts", import.meta.url), "utf8");
  const init = main.slice(main.indexOf("async function init()"));
  // Everything before init's first main-window-only branch runs in the timer window too.
  const both = init.slice(0, init.indexOf('appView === "main"')).replace(/\/\/.*$/gm, "");
  // Any other call there could read something on the timer window's behalf: a helper that
  // invokes, or invokeSnapshot. A new one must be looked at, and added here if it reads nothing.
  const calls = [...both.matchAll(/([\w.]+)\s*(?:<[^(]*?>)?\(/g)].map((m) => m[1]);
  assert.deepEqual([...new Set(calls)].sort(), ["if", "init", "render"]);
  // Every invoke names its command, typed or not.
  const reads = [...both.matchAll(/\binvoke\s*(?:<[^(]*?>)?\(\s*"(\w+)"/g)].map((m) => m[1]).sort();
  assert.equal(reads.length, calls.filter((name) => name === "invoke").length);
  assert.deepEqual(reads, []);
});
