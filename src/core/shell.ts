import { invoke } from "@tauri-apps/api/core";
import type { SessionSnapshot, SessionSummary } from "./types";
import { errorText } from "./dom";
import { pollsSnapshot } from "./format";
import { history, knownHistoryIds, setHistory, setLastError, snapshot } from "./state";
import type * as Main from "../main";

/** What lives in main.ts but other modules call: main hands these over once, at load. */
export let applySnapshot: typeof Main.applySnapshot;
export let bindEvents: typeof Main.bindEvents;
export let editorIsOpen: typeof Main.editorIsOpen;
export let refreshSnapshotNow: typeof Main.refreshSnapshotNow;
export let render: typeof Main.render;
export let runAction: typeof Main.runAction;

export function wire(parts: Pick<typeof Main, "applySnapshot" | "bindEvents" | "editorIsOpen" | "refreshSnapshotNow" | "render" | "runAction">): void {
  ({ applySnapshot, bindEvents, editorIsOpen, refreshSnapshotNow, render, runAction } = parts);
}

let pollId: number | null = null;
let snapshotInFlight = false;

export async function refreshSnapshot(): Promise<void> {
  // A slow tick must not be overtaken by the next one and then land its older snapshot.
  if (snapshotInFlight) {
    return;
  }
  snapshotInFlight = true;
  try {
    await refreshSnapshotNow();
  } finally {
    snapshotInFlight = false;
  }
}

const PRESERVE_SCROLL = [".voice-list", ".modal-panel"] as const;

export function captureUiState(): {
  winX: number;
  winY: number;
  scrolls: Array<[number, number]>;
  focusId: string;
  dialog: { key: string; button: string } | null;
  start: number | null;
  end: number | null;
} {
  const active = document.activeElement as HTMLInputElement | null;
  // Only a button: a field that lost its place must not hand its typing to one.
  const panel = active?.tagName === "BUTTON" && !active.id ? active.closest<HTMLElement>(".modal-panel") : null;
  return {
    winX: window.scrollX,
    winY: window.scrollY,
    scrolls: PRESERVE_SCROLL.map((sel) => {
      const el = document.querySelector<HTMLElement>(sel);
      return el ? [el.scrollLeft, el.scrollTop] : [0, 0];
    }),
    focusId: active?.id ?? "",
    dialog: active && panel ? { key: dialogKey(panel), button: JSON.stringify(active.dataset) } : null,
    start: active?.selectionStart ?? null,
    end: active?.selectionEnd ?? null,
  };
}

export function restoreUiState(state: ReturnType<typeof captureUiState>): void {
  PRESERVE_SCROLL.forEach((sel, i) => {
    const el = document.querySelector<HTMLElement>(sel);
    if (el) {
      el.scrollLeft = state.scrolls[i][0];
      el.scrollTop = state.scrolls[i][1];
    }
  });
  window.scrollTo(state.winX, state.winY);
  if (state.dialog && document.activeElement === document.body) {
    focusRedrawnButton(state.dialog);
  }
  if (!state.focusId) {
    return;
  }
  const el = document.getElementById(state.focusId) as HTMLInputElement | null;
  if (!el) {
    return;
  }
  el.focus();
  if (state.start === null) {
    return;
  }
  try {
    el.setSelectionRange(state.start, state.end ?? state.start);
  } catch {
    // not a text field
  }
}

/** The pressed button of a dialog that was redrawn has no id to find it by: focus goes to the one
 *  that does the same, else to the dialog's main button, so the next key isn't lost. */
function focusRedrawnButton({ key, button }: { key: string; button: string }): void {
  const panel = [...document.querySelectorAll<HTMLElement>(".modal-panel")].find((item) => dialogKey(item) === key);
  const buttons = [...(panel?.querySelectorAll<HTMLButtonElement>("button") ?? [])].filter((item) => !item.disabled);
  const same = buttons.find((item) => JSON.stringify(item.dataset) === button);
  (same ?? buttons.find((item) => item.classList.contains("primary")) ?? buttons[0])?.focus();
}

/**
 * Redraws one slot and wires it with the same bindEvents a full render uses; the rest of the page
 * stays as it is (its animations, hover and focus). A slot that isn't on the page has nothing to
 * redraw: the next full render draws it from the same state.
 */
export function paintSlot(id: string, html: string): HTMLElement | null {
  const slot = document.getElementById(id);
  if (!slot) {
    return null;
  }
  const ui = captureUiState();
  slot.innerHTML = html;
  bindEvents(slot);
  restoreUiState(ui);
  focusNewDialog();
  return slot;
}

/** The dialogs on the page at the last paint, by their titles' ids (classes for a busy panel,
 *  which has no title): one popup replaced by another of the same class is a new dialog. */
let openDialogs = new Set<string>();
const dialogKey = (panel: HTMLElement) => panel.getAttribute("aria-labelledby") ?? panel.className;

/** A dialog that just opened takes focus, so keys go to it: its `autofocus` field, else its first
 *  field or button. A dialog already up (a repaint after a click) keeps the focus where it was (restoreUiState). */
export function focusNewDialog(): void {
  const panels = [...document.querySelectorAll<HTMLElement>(".modal-panel")];
  const fresh = panels.filter((panel) => !openDialogs.has(dialogKey(panel)));
  openDialogs = new Set(panels.map(dialogKey));
  const panel = fresh[fresh.length - 1];
  if (panel && !panel.contains(document.activeElement)) {
    (panel.querySelector<HTMLElement>("[autofocus]") ?? panel.querySelector<HTMLElement>("input, textarea, select, button, [data-action]"))?.focus();
  }
}

export async function invokeSnapshot(command: string, args?: Record<string, unknown>, paint = true): Promise<boolean> {
  try {
    const next = await invoke<SessionSnapshot>(command, args);
    setLastError("");
    if (await applySnapshot(next)) {
      return true;
    }
  } catch (error) {
    setLastError(errorText(error));
    render();
    reconcilePolling();
    return false;
  }

  if (paint) {
    render();
  }
  reconcilePolling();
  return true;
}

/** The recent sessions, read when they change (a session ends, one is deleted or renamed); the
 *  snapshot doesn't carry them. */
export async function refreshHistory(): Promise<void> {
  setHistory(await invoke<SessionSummary[]>("get_history"));
}

export function reconcilePolling(): void {
  // A session that ended while a dialog was open still has its report to open once it closes.
  const reportWaits = history.some((item) => !knownHistoryIds.has(item.id));
  const shouldPoll = pollsSnapshot(snapshot) || reportWaits;
  if (shouldPoll && pollId === null) {
    pollId = window.setInterval(refreshSnapshot, 1000);
  } else if (!shouldPoll && pollId !== null) {
    window.clearInterval(pollId);
    pollId = null;
  }
}
