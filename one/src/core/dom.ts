import type { AppView } from "./types";
import { feedbackDuration } from "./format";

export const app = document.querySelector<HTMLDivElement>("#app")!;
export const appView: AppView = new URLSearchParams(window.location.search).get("view") === "overlay" ? "overlay" : "main";
document.body.classList.toggle("overlay-view", appView === "overlay");
// Made once and kept: a live region must already be in the page when its text changes, or
// screen readers skip the announcement. Empty, it draws nothing (styles.css).
const feedbackToast = document.createElement("div");
feedbackToast.className = "feedback-toast";
feedbackToast.setAttribute("role", "status");
document.body.appendChild(feedbackToast);
let feedbackTimer: number | undefined;

/** A popup: the backdrop, and the dialog named by its title. */
export function modal(cls: string, titleId: string, inner: string): string {
  return `
    <div class="modal-backdrop" role="presentation">
      <section class="modal-panel ${cls}" role="dialog" aria-modal="true" aria-labelledby="${titleId}">${inner}</section>
    </div>
  `;
}

/** A popup's heading with its one button. `eyebrow` and `title` are markup. */
export function modalHead(cls: "modal-head" | "voice-info-head", titleId: string, eyebrow: string, title: string, action: string, button = "Close"): string {
  return `
        <div class="${cls}">
          <div>
            <p class="eyebrow">${eyebrow}</p>
            <h2 id="${titleId}">${title}</h2>
          </div>
          <button class="small-button" type="button" data-action="${action}">${button}</button>
        </div>
  `;
}

/** A yes-or-no popup whose red button goes ahead. `body` is markup. */
export function confirmModal(titleId: string, eyebrow: string, title: string, body: string, cancel: [string, string], confirm: [string, string]): string {
  return modal("confirm-panel", titleId, `
        <div class="modal-head">
          <div>
            <p class="eyebrow">${eyebrow}</p>
            <h2 id="${titleId}">${escapeHtml(title)}</h2>
          </div>
        </div>
        ${body}
        <div class="modal-actions">
          <button type="button" data-action="${cancel[0]}">${escapeHtml(cancel[1])}</button>
          <button class="danger" type="button" data-action="${confirm[0]}">${escapeHtml(confirm[1])}</button>
        </div>
      `);
}

/** Whether the mouse, a pen or the space bar is held down: its click comes with the release. */
let pressed = false;
let pressTimer = 0;
const waiting = new Set<() => void>();

function press(): void {
  pressed = true;
  window.clearTimeout(pressTimer);
  // A release can go unseen (the pointer left the window): nothing waits longer than this.
  pressTimer = window.setTimeout(release, 5000);
}

function release(): void {
  pressed = false;
  window.clearTimeout(pressTimer);
  // The click comes right behind the release; a new press already down keeps them waiting.
  window.setTimeout(() => {
    if (!pressed) {
      const due = [...waiting];
      waiting.clear();
      due.forEach((paint) => paint());
    }
  });
}

window.addEventListener("pointerdown", (event) => !event.button && press(), true);
window.addEventListener("pointerup", release, true);
window.addEventListener("pointercancel", release, true);
window.addEventListener("keydown", (event) => event.key === " " && press(), true);
window.addEventListener("keyup", (event) => event.key === " " && release(), true);
// Not in the capture phase: there it would also hear a field losing focus to the press itself.
window.addEventListener("blur", release);

/**
 * Runs `paint` now, or once what is held down is released and its click has landed: a button
 * replaced between the press and the release gets no click.
 */
export function afterPointer(paint: () => void): void {
  if (pressed) {
    waiting.add(paint);
  } else {
    paint();
  }
}

export function showFeedback(message: string, durationMs = feedbackDuration(message)): void {
  toast(message, durationMs, false);
}

/** The toast for something refused or failed: red, so it never reads as done. */
export function showProblem(message: string, durationMs = feedbackDuration(message)): void {
  toast(message, durationMs, true);
}

function toast(message: string, durationMs: number, problem: boolean): void {
  feedbackToast.classList.toggle("is-problem", problem);
  feedbackToast.textContent = message;

  clearTimeout(feedbackTimer);
  feedbackTimer = window.setTimeout(() => {
    feedbackToast.textContent = "";
  }, durationMs);
}

/** A switch: a checkbox drawn as a track and a knob. The label around it is the caller's. */
export function toggle(id: string, checked: boolean, label: string, disabled = false): string {
  return `<span class="toggle-field">
    <input id="${id}" class="toggle-input" type="checkbox" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""} aria-label="${attr(label)}" />
    <span class="toggle-track" aria-hidden="true"><span class="toggle-knob"></span></span>
  </span>`;
}

/** The Enter that confirms Japanese or Chinese input is not a submit. WebKit reports it
 *  with isComposing false, so keyCode 229 (an IME key) is checked too. */
export function composing(event: KeyboardEvent): boolean {
  return event.isComposing || event.keyCode === 229;
}

export function label(value: string): string {
  return value.replace(/^\w/, (letter) => letter.toUpperCase());
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

const ESCAPES: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" };

export function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => ESCAPES[char]);
}

export const attr = escapeHtml;
