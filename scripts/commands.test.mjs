// Tauri runs a plain `fn` command on the main thread, so a slow database query or file read in
// one freezes every window. `npm run check` runs this: a command in lib.rs that locks the
// sessions (and so the database) or calls into the voice files must be async, unless it is
// listed below with the reason it has to stay on the main thread.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const MAIN_THREAD = {
  // In-memory getters: no I/O behind them.
  get_session_snapshot: "reads the session in memory",
  get_settings: "reads the settings in memory",
  get_rules: "reads the rules in memory",
  get_history: "reads the history list in memory",
  // Window work: these show, hide, raise or size windows.
  stop_session: "hides the timer and raises the main window",
  finish_practice: "brings the main window to the front",
  set_status_window_enabled: "shows or hides the timer window",
  set_status_window_on_top: "pins the timer window",
  set_status_window_size: "sizes and places the timer window",
};

const source = readFileSync(new URL("../src-tauri/src/lib.rs", import.meta.url), "utf8");

function commands() {
  const found = [];
  const pattern = /#\[tauri::command(\(async\))?\]\s*(?:\/\/[^\n]*\n\s*)*(pub\s+)?(async\s+)?fn\s+(\w+)/g;
  for (const match of source.matchAll(pattern)) {
    const start = match.index + match[0].length;
    const end = start + source.slice(start).search(/\n\}\r?\n/);
    found.push({
      name: match[4],
      async: Boolean(match[1] || match[3]),
      body: source.slice(start, end),
    });
  }
  return found;
}

test("commands that touch the database or voice files run off the main thread", () => {
  const all = commands();
  assert.ok(all.length > 50, `found only ${all.length} commands; the parser is broken`);
  const blocking = all
    .filter((command) => /\bsessions\(|\.storage\(\)|\bvoice::/.test(command.body))
    .filter((command) => !command.async && !(command.name in MAIN_THREAD))
    .map((command) => command.name);
  assert.deepEqual(blocking, []);
});

test("every main-thread exception is still a plain command", () => {
  const byName = Object.fromEntries(commands().map((command) => [command.name, command]));
  for (const name of Object.keys(MAIN_THREAD)) {
    assert.ok(byName[name], `${name} is not a command any more`);
    assert.equal(byName[name].async, false, `${name} is async now; take it off the list`);
  }
});
