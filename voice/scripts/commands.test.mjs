// Tauri runs a plain `fn` command on the main thread, so a slow database query, a file read or
// a wait for the sessions lock (which owns the database) in one freezes every window.
// `npm run check` runs this: a command in lib.rs that locks the sessions, directly or through
// a helper, or calls into the voice files must be async, unless it is listed below with the
// reason it has to stay on the main thread.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const MAIN_THREAD = {
  // Cheap reads of what the sessions hold in memory, asked for often. Each still waits while
  // another command holds the sessions lock.
  get_session_snapshot: "reads the session in memory",
  get_rules: "reads the rules in memory",
  get_history: "reads the history list in memory",
  set_status_window_size: "sizes, places and raises the timer window",
};

const source = readFileSync(new URL("../src-tauri/src/lib.rs", import.meta.url), "utf8");

/** Every top-level function, with the text of its body. */
function functions() {
  const found = [];
  const pattern = /^(#\[tauri::command(\(async\))?\]\s*(?:\/\/[^\n]*\n\s*)*)?(?:pub(?:\(crate\))?\s+)?(async\s+)?fn\s+(\w+)/gm;
  for (const match of source.matchAll(pattern)) {
    const start = match.index + match[0].length;
    const end = start + source.slice(start).search(/\n\}\r?\n/);
    found.push({
      name: match[4],
      command: Boolean(match[1]),
      async: Boolean(match[2] || match[3]),
      body: source.slice(start, end),
    });
  }
  return found;
}

function commands() {
  return functions().filter((fn) => fn.command);
}

/** Functions that lock the sessions or call the voice files, directly or through another. */
function blockingFunctions() {
  const all = functions();
  const direct = /\bsessions\(|\.sessions\.lock\(|\.storage\(\)|\bvoice::/;
  const blocking = new Set(all.filter((fn) => direct.test(fn.body)).map((fn) => fn.name));
  // A plain call, not a method or another module's function of the same name.
  const calls = (fn, name) => new RegExp(`(?<![.:\\w])${name}\\(`).test(fn.body);
  for (let grew = true; grew; ) {
    grew = false;
    for (const fn of all) {
      if (!blocking.has(fn.name) && [...blocking].some((name) => calls(fn, name))) {
        blocking.add(fn.name);
        grew = true;
      }
    }
  }
  return blocking;
}

test("commands that touch the database or voice files run off the main thread", () => {
  const all = commands();
  assert.ok(all.length > 50, `found only ${all.length} commands; the parser is broken`);
  const lockers = blockingFunctions();
  const blocking = all
    .filter((command) => lockers.has(command.name))
    .filter((command) => !command.async && !(command.name in MAIN_THREAD))
    .map((command) => command.name);
  assert.deepEqual(blocking, []);
});

test("every main-thread exception is still a plain command that blocks", () => {
  const byName = Object.fromEntries(commands().map((command) => [command.name, command]));
  const lockers = blockingFunctions();
  for (const name of Object.keys(MAIN_THREAD)) {
    assert.ok(byName[name], `${name} is not a command any more`);
    assert.equal(byName[name].async, false, `${name} is async now; take it off the list`);
    assert.ok(lockers.has(name), `${name} no longer locks the sessions; take it off the list`);
  }
});
