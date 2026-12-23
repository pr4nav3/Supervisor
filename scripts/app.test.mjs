// What the screens do with typing, answers and data, run on the screens themselves
// (load-screens.mjs stands in for the page and the backend).
import { test } from "node:test";
import assert from "node:assert/strict";
import { backend, element, toast } from "./load-screens.mjs";

const rules = await import("../src/screens/rules.ts");
const shell = await import("../src/core/shell.ts");
const dom = await import("../src/core/dom.ts");
const state = await import("../src/core/state.ts");
const history = await import("../src/screens/history.ts");
const report = await import("../src/screens/report.ts");
const voice = await import("../src/screens/voice.ts");
const lines = await import("../src/screens/lines.ts");
const cards = await import("../src/core/cards.ts");
const session = await import("../src/screens/session.ts");

const nothing = () => {};
shell.wire({ applySnapshot: nothing, bindEvents: nothing, editorIsOpen: () => false, refreshSnapshotNow: nothing, render: nothing, runAction: nothing });
state.setActiveTab("settings");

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

test("an address typed over a guessed one stays on when the rule is renamed", async () => {
  state.setSiteNames({ "netflix.com": "Netflix" });
  const editor = await typeName("Netflix");
  assert.equal(editor.site, "netflix.com");
  rules.ruleEditorInput({ id: "rule-site", value: "netflix.com/browse" });
  rules.ruleEditorInput({ id: "rule-name", value: "Shows" });
  assert.deepEqual([editor.site, editor.siteOn], ["netflix.com/browse", true]);
});

test("a refusal's toast is red, and the next good one is green again", () => {
  dom.showProblem("Name the session");
  assert.deepEqual(toast(), { text: "Name the session", problem: true });
  dom.showFeedback("Line saved");
  assert.deepEqual(toast(), { text: "Line saved", problem: false });
});
