import { invoke } from "@tauri-apps/api/core";
import type { AppRule, RuleEditor, RulesSaved } from "../core/types";
import { attr, errorText, escapeHtml, showFeedback, showProblem } from "../core/dom";
import { appNames, displayName, setLastError, siteNames } from "../core/state";
import { render } from "../core/shell";
import { firstRunOpen, paintFirstRun } from "./firstRun";
import { paintPreflightLayer, preflightOpen } from "./preflight";
import { paintSessionRulesLayer, sessionRulesOpen } from "./session";

export let permanentRules: AppRule[] = [];
export function setPermanentRules(value: AppRule[]): void {
  permanentRules = value;
}
/** What each rule's chip says, by `ruleKey`; null until read. A website and an app with the same name
 *  are one chip. */
let ruleNames: Record<string, string> | null = null;
export function setRuleNames(value: Record<string, string> | null): void {
  ruleNames = value;
}
export let ruleEditor: RuleEditor | null = null;
export function setRuleEditor(value: RuleEditor | null): void {
  ruleEditor = value;
}

/** The same rule, however it was typed: matching ignores case, so the chips must too. */
export function sameRule(a: AppRule, b: AppRule): boolean {
  return a.target === b.target && a.value.toLowerCase() === b.value.toLowerCase();
}

const ruleKey = (rule: AppRule) => `${rule.target}:${rule.value.toLowerCase()}`;

export function ruleName(rule: AppRule): string {
  return ruleNames?.[ruleKey(rule)] ?? displayName(rule.target, rule.value, rule.value);
}

/** One chip: the rules that share a name, newest first. Behind it, each rule still works alone. */
export interface Distraction {
  name: string;
  rules: AppRule[];
}

export function distractions(): Distraction[] {
  const groups = new Map<string, Distraction>();
  for (const rule of permanentRules.slice().reverse()) {
    const name = ruleName(rule);
    const group = groups.get(name.toLowerCase());
    if (group) {
      group.rules.push(rule);
    } else {
      groups.set(name.toLowerCase(), { name, rules: [rule] });
    }
  }
  return [...groups.values()];
}

const GLOBE_ICON = `<svg class="rule-icon" viewBox="0 0 12 12" aria-hidden="true"><circle cx="6" cy="6" r="5" fill="none" stroke="currentColor" stroke-width="1.3"/><ellipse cx="6" cy="6" rx="2.2" ry="5" fill="none" stroke="currentColor" stroke-width="1.1"/><path d="M1 6h10" stroke="currentColor" stroke-width="1.1"/></svg>`;
const APP_ICON = `<svg class="rule-icon" viewBox="0 0 12 12" aria-hidden="true"><rect x="1" y="1.5" width="10" height="9" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M1 4.2h10" stroke="currentColor" stroke-width="1.3"/></svg>`;

/** A chip's name and what it covers: a globe for a website, a window for an app. */
export function chipContent(group: Distraction): string {
  const site = group.rules.some((rule) => rule.target === "website");
  const app = group.rules.some((rule) => rule.target === "app");
  const covers = site && app ? "Website and app" : site ? "Website" : "App";
  return `${escapeHtml(group.name)}<span class="rule-chip-kinds" role="img" aria-label="${covers}">${site ? GLOBE_ICON : ""}${app ? APP_ICON : ""}</span>`;
}

/** The one list. Chips open the editor; the same component serves Settings and the live dialog. */
export function renderRuleManager(title: string): string {
  const groups = distractions();
  return `
    <div class="rule-manager permanent-rule-manager">
      <div class="rule-toolbar">
        <div>
          ${title ? `<p class="eyebrow">${escapeHtml(title)}</p>` : ""}
          <strong>Everything else counts as work.</strong>
        </div>
        <div class="rule-toolbar-actions">
          <button class="primary add-rule-button" type="button" data-rule-action="add">+ Add</button>
        </div>
      </div>
      ${ruleEditor ? renderRuleEditor(ruleEditor) : ""}
      <div class="rule-group">
        <div class="rule-chip-list">
          ${
            groups.length === 0
              ? `<span class="no-session-rules">None yet. Add the sites and apps that pull you off task.</span>`
              : groups
                  .map(
                    (group, index) => `
                      <button class="rule-chip rule-chip-distracting" type="button" data-rule-action="edit" data-rule-index="${index}">${chipContent(group)}</button>
                    `,
                  )
                  .join("")
          }
        </div>
      </div>
    </div>
  `;
}

/** An address rather than a name: no spaces and a dot before a two-letter ending. */
function looksLikeAddress(text: string): boolean {
  return /^(https?:\/\/)?[^\s/]+\.[a-z]{2,}(\/\S*)?$/i.test(text.trim());
}

/** Whether an app by this lowercased name has been seen on this computer. */
function seenApp(lower: string): boolean {
  return Object.hasOwn(appNames, lower) || Object.values(appNames).some((app) => app.toLowerCase() === lower);
}

/** Discord.exe, or an app already seen whose name has a dot (Battle.net): an app, not an address. */
function isProgram(lower: string): boolean {
  return lower.endsWith(".exe") || seenApp(lower);
}

const isAddress = (name: string) => looksLikeAddress(name) && !isProgram(name.trim().toLowerCase());

/** Typing the name fills what Supervisor can guess. Each box follows the name until the user types
 *  in it; each part is turned on or off until the user clicks its button. A known site's name or an
 *  address turns Website on, and an address stays when the name then changes to words; App is on
 *  for a name that isn't a known site, or for an app already seen on this computer. */
function fillFromName(editor: RuleEditor, before: string): void {
  const name = editor.name.trim();
  const lower = name.toLowerCase();
  const address = isAddress(name);
  // Backspacing over reddit.com passes reddit.co, which nobody meant: the address is what stood
  // before the deleting began.
  const backspaced = before.startsWith(editor.name) && before.length - editor.name.length === 1;
  if (!backspaced && (address || isAddress(before))) {
    editor.typedAddress = address ? name : before.trim();
  }
  // Discord.exe was Discord.ex a letter ago, and Paint.NET 5 was Paint.NET.
  const goesOn = !address && editor.typedAddress && lower.startsWith(editor.typedAddress.toLowerCase());
  if (isProgram(lower) || goesOn) {
    editor.typedAddress = undefined;
  }
  const knownSite = Object.keys(siteNames).find((key) => siteNames[key].toLowerCase() === lower);
  const site = address ? name : knownSite ?? editor.typedAddress ?? "";
  if (!editor.siteTouched) {
    editor.site = site;
  }
  if (!editor.siteOnTouched) {
    editor.siteOn = Boolean(site);
  }
  if (!editor.appTouched) {
    editor.app = address ? "" : name;
  }
  if (!editor.appOnTouched) {
    editor.appOn = Boolean(name) && !address && (!site || seenApp(lower));
  }
}

function appHint(editor: RuleEditor): string {
  const text = editor.app.trim();
  const lower = text.toLowerCase();
  // An app Supervisor hasn't seen is caught only by its exact name, and "Teams" isn't "Microsoft Teams".
  const like = !seenApp(lower) && text.length >= 3 ? Object.values(appNames).find((app) => app.toLowerCase().includes(lower)) : undefined;
  return like ? `Did you mean ${like}? Type its full name.` : "Type it as the app spells it on this computer.";
}

function renderRuleParts(editor: RuleEditor): string {
  const part = (kind: "site" | "app", on: boolean, icon: string, label: string, body: string) => `
    <div class="rule-part">
      <button class="rule-part-pick ${on ? "is-on" : ""}" type="button" data-rule-action="part" data-rule-part="${kind}" aria-pressed="${on}">${icon}${label}</button>
      <div class="rule-part-body">${body}</div>
    </div>`;
  return `
    ${part("site", editor.siteOn, GLOBE_ICON, "Website", `
      <input id="rule-site" maxlength="300" spellcheck="false" aria-label="Website address" value="${attr(editor.siteOn ? editor.site : "")}" placeholder="${editor.siteOn ? "Its address, like netflix.com" : "Click Website to catch its site too"}" ${editor.siteOn ? "" : "disabled"} />
      ${editor.siteOn ? `<small class="rule-part-hint">Type the address exactly. One wrong letter and nothing gets caught.</small>` : ""}`)}
    ${part("app", editor.appOn, APP_ICON, "App", `
      <input id="rule-app" maxlength="60" spellcheck="false" aria-label="App name" value="${attr(editor.appOn ? editor.app : "")}" placeholder="${editor.appOn ? "The app's name, like Spotify" : "Click App to catch an app too"}" ${editor.appOn ? "" : "disabled"} />
      ${editor.appOn ? `<small class="rule-part-hint" id="rule-app-hint">${escapeHtml(appHint(editor))}</small>` : ""}`)}
    ${editor.error ? `<p class="rule-editor-error" role="alert">${escapeHtml(editor.error)}</p>` : ""}
  `;
}

/** On the question, Keep it sits where Delete was: a double click on Delete deletes nothing. */
export function renderRuleEditor(editor: RuleEditor): string {
  const editing = editor.group !== null;
  return `
    <form class="rule-editor" data-rule-form="rules" autocomplete="off">
      <label class="rule-name-field">
        <span>Name</span>
        <input id="rule-name" name="name" maxlength="60" spellcheck="false" value="${attr(editor.name)}" placeholder="Netflix, Steam or reddit.com" />
      </label>
      <div class="rule-parts" id="rule-parts">${renderRuleParts(editor)}</div>
      ${
        editing && editor.confirmDelete
          ? `<div class="rule-editor-actions">
              <span class="rule-editor-ask">Stop counting ${escapeHtml(editor.group!.name)} as a distraction?</span>
              <button type="button" data-rule-action="keep">Keep it</button>
              <button class="danger" type="button" data-rule-action="delete">Delete</button>
            </div>`
          : `<div class="rule-editor-actions">
              <button class="primary" type="submit">Save</button>
              ${editing ? `<button class="danger" type="button" data-rule-action="delete">Delete</button>` : ""}
              <button type="button" data-rule-action="cancel">Cancel</button>
            </div>`
      }
    </form>
  `;
}

/** Repaints the Website and App rows only, so the Name box keeps its cursor. */
function paintRuleEditorLive(): void {
  const parts = document.getElementById("rule-parts");
  if (ruleEditor && parts) {
    parts.innerHTML = renderRuleParts(ruleEditor);
  }
}

/** Typing in the editor: the name fills the parts; a part typed in is the user's from then on. */
export function ruleEditorInput(input: HTMLInputElement): void {
  const editor = ruleEditor;
  if (!editor) {
    return;
  }
  editor.error = "";
  if (input.id === "rule-name") {
    const before = editor.name;
    editor.name = input.value;
    fillFromName(editor, before);
    paintRuleEditorLive();
    return;
  }
  document.querySelector(".rule-editor-error")?.remove(); // the boxes aren't redrawn while typed in
  if (input.id === "rule-site") {
    editor.site = input.value;
    editor.siteTouched = true;
    editor.siteOnTouched = true;
  } else if (input.id === "rule-app") {
    editor.app = input.value;
    editor.appTouched = true;
    editor.appOnTouched = true;
    const hint = document.getElementById("rule-app-hint");
    if (hint) {
      hint.textContent = appHint(editor);
    }
  }
}

/** The rule editor shows on the start screen, in the session's distractions box, or in Settings. */
export function paintRuleEditorHost(): void {
  if (firstRunOpen) {
    paintFirstRun();
  } else if (preflightOpen) {
    paintPreflightLayer();
  } else if (sessionRulesOpen) {
    paintSessionRulesLayer();
  } else {
    render();
  }
}

/** The website and app rows a chip stands for: its first website and its first app. */
function groupParts(group: Distraction): { site?: AppRule; app?: AppRule } {
  return {
    site: group.rules.find((rule) => rule.target === "website"),
    app: group.rules.find((rule) => rule.target === "app"),
  };
}

/** The editor as it opens: a chip's own name and parts, or empty to add one. */
function editorFor(group: Distraction | null): RuleEditor {
  const { site, app } = group ? groupParts(group) : {};
  const touched = group !== null;
  return {
    group,
    name: group?.name ?? "",
    site: site?.value ?? "",
    siteOn: Boolean(site),
    siteTouched: touched,
    siteOnTouched: touched,
    app: app ? appNames[app.value.toLowerCase()] ?? app.value : "",
    appOn: Boolean(app),
    appTouched: touched,
    appOnTouched: touched,
    error: "",
  };
}

/** For the button that goes on past an open editor: what was typed is saved as Save would, and an
 *  untouched or empty editor just closes. False when it is refused: stay, the editor says why. */
export async function savePendingRule(): Promise<boolean> {
  const typed = (editor: RuleEditor) => [editor.name, editor.siteOn ? editor.site : "", editor.appOn ? editor.app : ""].map((text) => text.trim()).join("\n");
  if (ruleEditor && typed(ruleEditor).trim() && typed(ruleEditor) !== typed(editorFor(ruleEditor.group))) {
    return (await saveRuleForm()) && !ruleEditor;
  }
  ruleEditor = null;
  return true;
}

export async function handleRuleAction(button: HTMLButtonElement): Promise<void> {
  const action = button.dataset.ruleAction;
  if (!action) {
    return;
  }

  if (action === "add") {
    ruleEditor = editorFor(null);
    paintRuleEditorHost();
    document.getElementById("rule-name")?.focus();
    return;
  }

  if (action === "cancel") {
    ruleEditor = null;
    paintRuleEditorHost();
    return;
  }

  if (action === "keep") {
    if (ruleEditor) {
      ruleEditor.confirmDelete = false;
      paintRuleEditorHost();
    }
    return;
  }

  if (action === "part") {
    const editor = ruleEditor;
    if (!editor) {
      return;
    }
    editor.error = "";
    if (button.dataset.rulePart === "site") {
      editor.siteOn = !editor.siteOn;
      editor.siteOnTouched = true;
    } else {
      editor.appOn = !editor.appOn;
      editor.appOnTouched = true;
    }
    paintRuleEditorLive();
    const turnedOn = button.dataset.rulePart === "site" ? editor.siteOn : editor.appOn;
    if (turnedOn) {
      document.getElementById(button.dataset.rulePart === "site" ? "rule-site" : "rule-app")?.focus();
    }
    return;
  }

  if (action === "edit") {
    const group = distractions()[Number(button.dataset.ruleIndex)];
    if (!group) {
      return;
    }
    ruleEditor = editorFor(group);
    paintRuleEditorHost();
    return;
  }

  if (action === "delete") {
    const editor = ruleEditor;
    if (!editor?.group) {
      return;
    }
    // The first press asks; the second, on the question, deletes.
    if (!editor.confirmDelete) {
      editor.confirmDelete = true;
      paintRuleEditorHost();
      return;
    }
    const gone = new Set(editor.group.rules.map(ruleKey));
    ruleEditor = null;
    const refused = (await saveRules(permanentRules.filter((rule) => !gone.has(ruleKey(rule))))) || (await saveRuleNames({}));
    if (refused) {
      showProblem(refused);
    }
    render();
  }
}

function showEditorError(editor: RuleEditor, message: string): void {
  if (ruleEditor === editor) {
    editor.error = message;
    paintRuleEditorLive();
    // The start screen's list may be folded or scrolled away. To the middle: its Start button
    // stays over the foot of the panel.
    const error = document.querySelector(".rule-editor-error");
    const list = error?.closest("details");
    list?.setAttribute("open", "");
    error?.scrollIntoView({ block: list ? "center" : "nearest" });
  }
}

/** A save on its way: the editor stays open until it is done, and Save pressed again adds nothing. */
let saving: Promise<boolean> | null = null;

/** Saves the open editor and closes it. False when it is refused: it stays open and says why. */
export function saveRuleForm(): Promise<boolean> {
  saving ??= saveEditor().finally(() => (saving = null));
  return saving;
}

async function saveEditor(): Promise<boolean> {
  const editor = ruleEditor;
  if (!editor) {
    return false;
  }
  if (!editor.siteOn && !editor.appOn) {
    showEditorError(editor, "Turn on Website, App or both.");
    return false;
  }
  let site: AppRule | null = null;
  let app: AppRule | null = null;
  try {
    if (editor.siteOn) {
      const text = editor.site.trim();
      if (!text) {
        showEditorError(editor, "Type the website's address, like netflix.com.");
        return false;
      }
      site = await invoke<AppRule>("resolve_rule_input", { text });
      if (site.target !== "website") {
        showEditorError(editor, "That isn't a website address. Type one like netflix.com.");
        return false;
      }
    }
    if (editor.appOn) {
      const text = editor.app.trim();
      if (!text) {
        showEditorError(editor, "Type the app's name, like Spotify.");
        return false;
      }
      // An app left as it was is still that app, even when another one shares its name.
      const own = editor.group ? groupParts(editor.group).app : undefined;
      app = own && (appNames[own.value.toLowerCase()] ?? own.value) === text ? own : await invoke<AppRule>("resolve_app_input", { text });
    }
  } catch (error) {
    showEditorError(editor, errorText(error));
    return false;
  }
  if (ruleEditor !== editor) {
    return false;
  }

  // The chip's name: what was typed, unless that was the address itself; then the site's own name.
  const typed = editor.name.trim();
  const name =
    typed && !looksLikeAddress(typed)
      ? typed
      : site
        ? siteNames[site.value] ?? site.value
        : appNames[app!.value.toLowerCase()] ?? app!.value;
  const added = [site, app].filter((rule): rule is AppRule => rule !== null);
  const addedKeys = new Set(added.map(ruleKey));
  // Editing replaces the website and app the chip showed, in their place, so the chip stays where
  // it was; anything else under its name stays too. A new chip goes at the front (the list's end).
  const replaced = new Set(
    editor.group ? Object.values(groupParts(editor.group)).filter((rule): rule is AppRule => Boolean(rule)).map(ruleKey) : [],
  );
  const kept = permanentRules.filter((rule) => !replaced.has(ruleKey(rule)) && !addedKeys.has(ruleKey(rule)));
  const firstReplaced = permanentRules.findIndex((rule) => replaced.has(ruleKey(rule)));
  const at = firstReplaced < 0 ? 0 : permanentRules.slice(0, firstReplaced).filter((rule) => !replaced.has(ruleKey(rule)) && !addedKeys.has(ruleKey(rule))).length;
  const rules = [...kept.slice(0, at), ...added, ...kept.slice(at)];
  // A website or app another chip had moves to this one, and that chip may vanish: say so.
  const moved = permanentRules
    .filter((rule) => addedKeys.has(ruleKey(rule)) && !replaced.has(ruleKey(rule)) && ruleName(rule).toLowerCase() !== name.toLowerCase())
    .map((rule) => `${rule.target === "app" ? displayName("app", rule.value, rule.value) : rule.value} moved from ${ruleName(rule)} to ${name}`);
  const refused = await saveRules(rules);
  if (refused) {
    showEditorError(editor, refused);
    return false;
  }
  const unnamed = await saveRuleNames(Object.fromEntries(added.map((rule) => [ruleKey(rule), name])));
  if (unnamed) {
    // The list is saved, so Save again edits the chip it made, under the name that has for now.
    editor.group = { name: ruleName(added[0]), rules: added };
    paintRuleEditorHost();
    showEditorError(editor, unnamed);
    return false;
  }
  if (ruleEditor === editor) {
    ruleEditor = null;
  }
  render();
  if (moved.length) {
    showFeedback(moved.join("; "));
  }
  return true;
}

/** Saves the list. Why it was refused, or "" once saved; a refusal leaves the old list. */
async function saveRules(next: AppRule[]): Promise<string> {
  try {
    // The timer window can add rules behind this window's back: anything in the backend's fresh
    // list that this window never had joins the list (at the front, as the newest), and this
    // window's own order, with its edit applied, is kept.
    const before = new Set(permanentRules.map(ruleKey));
    const after = new Set(next.map(ruleKey));
    const fresh = await invoke<AppRule[]>("get_rules");
    const concurrent = fresh.filter((rule) => !before.has(ruleKey(rule)) && !after.has(ruleKey(rule)));
    const saved = await invoke<RulesSaved>("update_rules", { rules: [...concurrent, ...next] });
    permanentRules = saved.rules;
    setLastError("");
    return "";
  } catch (error) {
    return errorText(error);
  }
}

/** Saves the chip names: `named` sets names for those rules, and a name whose rule is gone is
 *  dropped. Why it was refused, or "" once saved. */
async function saveRuleNames(named: Record<string, string>): Promise<string> {
  const kept = new Set(permanentRules.map(ruleKey));
  try {
    // The whole set is written: names that couldn't be read at launch are read first, not erased.
    ruleNames ??= await invoke<Record<string, string>>("get_rule_names");
    const names = Object.fromEntries(
      Object.entries({ ...ruleNames, ...named }).filter(([key]) => kept.has(key)),
    );
    ruleNames = await invoke<Record<string, string>>("set_rule_names", { names });
    return "";
  } catch (error) {
    return errorText(error);
  }
}

export function cloneRules(rules: AppRule[]): AppRule[] {
  return rules.map((rule) => ({ ...rule }));
}
