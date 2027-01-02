import { invoke } from "@tauri-apps/api/core";
import { emit } from "@tauri-apps/api/event";
import type { AppRule, CurrentSession, NudgeVoice, PomodoroStatus } from "../core/types";
import { cardLineComing, formatHours } from "../core/format";
import { afterPointer, app, attr, errorText, escapeHtml, showFeedback, toggle } from "../core/dom";
import { setLastError, settings, snapshot } from "../core/state";
import { bindEvents, invokeSnapshot, render } from "../core/shell";
import { sameRule } from "./rules";
import { CAMERA_DOWN_COPY, cameraDown } from "./webcam";
import {
  breakOverLine, isOnBreak, liveTimer, renderRoundDots, resumeLabel, stateLook,
} from "./session";

export let overlayMoreOpen = false;
export function setOverlayMoreOpen(value: boolean): void {
  overlayMoreOpen = value;
}
export let distractionDismissedFor = "";
/** How many reminders the session had given when the card was dismissed: the next one brings it back. */
let dismissedAtNudges = 0;
export let distractionLatchKey = "";
let distractionLatchLabel = "";
/** The rule the card is for, so Allow once allows it even after a switch to another window. */
let distractionLatchRule: AppRule | null = null;
/** Where the page is to draw: the corner timer, or a card ("interrupt") in the middle. */
export let overlayPlacement = "corner";
/** Where the page last drew, and whether the window is out of view for a move from there. */
let drawnPlacement = "corner";
let movingOut: "" | "pending" | "done" = "";
/** What the window was last asked for, so a redraw that changes nothing asks for nothing. */
let lastOverlayFit = "";
/** The line the main window last chose (it plays every line) and what it said of it since,
 *  stamped when it was chosen. */
let overlayVoice: (NudgeVoice & { at: number }) | null = null;
/** The voice row of the card on screen, settled when the card is first drawn: the line it shows
 *  (none: no row) and, once drawn, how many lines of text it took, which it keeps for a later
 *  line so the card never changes size. */
let cardVoice: { since: number; voice: NudgeVoice | null; lines: number } = { since: 0, voice: null, lines: 0 };
/** A card waits at most this long, the page keeping what it shows, to hear which line the main
 *  window chose: it says so one message after the card's own push, before the audio loads. */
const CARD_LINE_WAIT = 1000;
let lineWait = 0;
/** When the current distraction card first showed. */
let distractionLatchedAt = 0;
/** The Pomodoro moment card on screen ("<session>:<moment>"), when it showed, and the last one
 *  the user closed. A new moment (the break running out) brings the next card. */
let momentKey = "";
let momentShownAt = 0;
let momentDismissed = "";

/** Quit's question is in front, in the middle of the main window, where a card would cover it: a
 *  card, up already or not, waits and comes after Cancel if it is still due. */
let quitAsked = false;
let quitAnswered = 0;
/** Cancel's second press, in a double click, would land on the button of a card that came at once:
 *  it comes after the slowest double click Windows can be set to. */
export function setQuitAsked(value: boolean): void {
  window.clearTimeout(quitAnswered);
  if (value) {
    quitAsked = true;
    render();
  } else if (quitAsked) {
    quitAnswered = window.setTimeout(() => {
      quitAsked = false;
      render();
    }, 900);
  }
}

export function renderOverlay(current: CurrentSession | null): string {
  updateDistractionLatch(current);
  const due = distractionIsActive();
  const distraction = due && !quitAsked;
  const moment = !due && Boolean(current) && momentCardActive(current) && !quitAsked;
  window.clearTimeout(lineWait);
  lineWait = 0;
  if (current && (distraction || moment) && !settleCardVoice(current, distraction)) {
    return app.innerHTML;
  }
  overlayPlacement = distraction || moment ? "interrupt" : "corner";
  if (distraction) {
    return renderDistractionOverlay(current as CurrentSession);
  }
  return moment ? renderMomentOverlay(current as CurrentSession) : renderCornerOverlay(current);
}

/** Settles the card's voice row before its first draw: the line the main window chose for it,
 *  or no row when no line comes (no voice picked, reminders muted, no line for the moment, a
 *  card that came without a reminder). False while the card should wait to hear which. */
function settleCardVoice(current: CurrentSession, distraction: boolean): boolean {
  const since = distraction ? distractionLatchedAt : momentShownAt;
  if (cardVoice.since === since) {
    return true;
  }
  // The choice can land a moment before this window has the card.
  const heard = overlayVoice;
  const voice = heard && heard.moment === (distraction ? "nudge" : "roundover") && heard.at >= since - 1000 ? heard : null;
  const left = since + CARD_LINE_WAIT - Date.now();
  if (!voice && left > 0 && cardLineComing(current, distraction, settings.voice_profile)) {
    lineWait = window.setTimeout(render, left);
    return false;
  }
  cardVoice = { since, voice: voice?.line ? voice : null, lines: 0 };
  return true;
}

/** News of a line from the main window. A card waiting to hear draws now; a card showing its
 *  row swaps the row alone, at the size it has, so the card's entrance (a new tomato dropping
 *  in) doesn't replay. A card drawn without a row keeps it that way. */
export function overlayVoiceArrived(news: NudgeVoice): void {
  const last = overlayVoice;
  if (news.pending || !last || news.turn > last.turn) {
    overlayVoice = { ...news, at: Date.now() };
  } else if (news.turn === last.turn) {
    overlayVoice = { ...news, at: last.at };
  } else {
    return;
  }
  if (lineWait) {
    render();
    return;
  }
  if (!cardVoice.voice || news.moment !== cardVoice.voice.moment || !news.line) {
    return;
  }
  // Kept also before the card is drawn: its window can still be on the way out of view.
  cardVoice.voice = news;
  afterPointer(drawVoiceRow);
}

function drawVoiceRow(): void {
  const row = document.querySelector(".interrupt-voice");
  if (row && cardVoice.voice) {
    row.outerHTML = renderVoiceRow(cardVoice.voice, cardVoice.lines).trim();
  }
}

function renderCornerOverlay(current: CurrentSession | null): string {
  // Muting keeps recording; only Pause holds the timer.
  const held = current?.status === "paused";
  const nudgesMuted = current?.status === "snoozed";
  const pinned = settings.status_window_on_top;
  const { title, colour } = stateLook(current);
  return `
    <main class="overlay-shell">
      <section class="state-slab overlay-slab ${colour}">
        ${nudgesMuted ? `<span class="overlay-muted-tag" title="Reminders muted. Still tracking.">Muted</span>` : current && cameraDown(current) ? `<span class="overlay-muted-tag" title="${attr(CAMERA_DOWN_COPY)}">No camera</span>` : ""}
        <h2 aria-live="polite">${escapeHtml(title)}</h2>
        <p>${escapeHtml(current?.goal ?? "No session running.")}</p>
        ${current ? renderOverlayProgress(current) : ""}
      </section>
      ${current ? renderOverlayActions(current, held, nudgesMuted, pinned) : ""}
    </main>
  `;
}

const OVERLAY_PAUSE_ICON = `<svg viewBox="0 0 14 14" aria-hidden="true"><rect x="2" y="1.5" width="3.6" height="11" rx="1" fill="currentColor"/><rect x="8.4" y="1.5" width="3.6" height="11" rx="1" fill="currentColor"/></svg>`;
const OVERLAY_PLAY_ICON = `<svg viewBox="0 0 14 14" aria-hidden="true"><path d="M3 1.5v11L12 7z" fill="currentColor"/></svg>`;
const OVERLAY_STOP_ICON = `<svg viewBox="0 0 14 14" aria-hidden="true"><rect x="2" y="2" width="10" height="10" rx="1.5" fill="currentColor"/></svg>`;

/** One row: pause or play, stop, then More filling the rest; the menu is its own card below.
 *  A break waiting on the next round puts "Start round 3" on a row of its own first. */
function renderOverlayActions(current: CurrentSession, held: boolean, nudgesMuted: boolean, pinned: boolean): string {
  const label = resumeLabel(current);
  const roundStart = held && isOnBreak(current) && Boolean(current.pomodoro);
  const first = roundStart
    ? `<button class="primary overlay-round" type="button" data-action="resume">${escapeHtml(label)}</button>`
    : `<button class="overlay-icon ${held ? "primary" : "overlay-pause"}" type="button" data-action="${held ? "resume" : "pause"}" title="${label}" aria-label="${label}">${held ? OVERLAY_PLAY_ICON : OVERLAY_PAUSE_ICON}</button>`;
  return `
    <div class="overlay-actions ${roundStart ? "is-round" : ""}">
      ${first}
      <button class="overlay-icon danger" type="button" data-action="stop" title="End session" aria-label="End session">${OVERLAY_STOP_ICON}</button>
      <button class="overlay-more ${overlayMoreOpen ? "is-open" : ""}" type="button" data-action="toggle-overlay-more" aria-expanded="${overlayMoreOpen}">More</button>
    </div>
    ${overlayMoreOpen ? renderOverlayMoreBody(current, held, nudgesMuted, pinned) : ""}
  `;
}

function renderOverlayMoreBody(current: CurrentSession, held: boolean, nudgesMuted: boolean, pinned: boolean): string {
  return `
    <div class="overlay-more-body">
      ${isOnBreak(current) ? "" : renderOverlayWatchControls(current, held, nudgesMuted)}
      <button class="overlay-pin" type="button" data-action="${pinned ? "unpin-window" : "pin-window"}">${pinned ? "Unpin window" : "Pin window"}</button>
    </div>
  `;
}

/** More opens and closes in place. Redrawing the whole card for it made the card flash while
 *  the page was rebuilt; now only the menu comes and goes, and the window is fitted after. */
function paintOverlayMore(): void {
  const current = snapshot?.current ?? null;
  const actions = document.querySelector<HTMLElement>(".overlay-actions");
  const more = actions?.querySelector<HTMLButtonElement>(".overlay-more");
  if (!current || !actions || !more) {
    render();
    return;
  }
  more.classList.toggle("is-open", overlayMoreOpen);
  more.setAttribute("aria-expanded", String(overlayMoreOpen));
  const body = actions.nextElementSibling;
  if (body?.classList.contains("overlay-more-body")) {
    body.remove();
  }
  if (overlayMoreOpen) {
    actions.insertAdjacentHTML(
      "afterend",
      renderOverlayMoreBody(current, current.status === "paused", current.status === "snoozed", settings.status_window_on_top),
    );
    const added = actions.nextElementSibling;
    if (added) {
      bindEvents(added);
    }
  }
  fitOverlayWindow();
}

/** A round just ended or its break ran out, and the user hasn't closed that card. */
function momentCardActive(current: CurrentSession | null): boolean {
  const pomodoro = current?.pomodoro;
  if (!current || !pomodoro || pomodoro.phase === "work" || pomodoro.moments === 0) {
    return false;
  }
  const key = `${current.id}:${pomodoro.moments}`;
  if (key !== momentKey) {
    momentKey = key;
    momentShownAt = Date.now();
  }
  return momentDismissed !== key;
}

/** Round over (yellow): the round's title and time, a tomato per round, the voice, one button.
 *  Break over (green): just that, the voice, and the button that starts the next round. */
function renderMomentOverlay(current: CurrentSession): string {
  const pomodoro = current.pomodoro as PomodoroStatus;
  if (pomodoro.phase === "break_over") {
    return `
      <main class="overlay-shell overlay-interrupt">
        <section class="state-slab interrupt-alert moment-break-over">
          <h2 class="moment-title">Break over.</h2>
          <p class="moment-goal">${breakOverLine(pomodoro)}</p>
          <div class="moment-gap"></div>
        </section>
        <div class="interrupt-actions">
          <button class="primary" type="button" data-action="resume">Start round ${pomodoro.round + 1}</button>
        </div>
      </main>
    `;
  }
  const focused = pomodoro.rounds_focused_seconds[pomodoro.round - 1] ?? 0;
  return `
    <main class="overlay-shell overlay-interrupt">
      <section class="state-slab interrupt-alert moment-round-over">
        <h2 class="moment-title">Round ${pomodoro.round} done.</h2>
        <p class="moment-goal">${escapeHtml(current.goal)}</p>
        <div class="tomatoes" aria-label="${pomodoro.round} of ${pomodoro.rounds} rounds done">
          ${Array.from({ length: pomodoro.rounds }, (_, index) => `<span class="tomato ${index < pomodoro.round ? "is-done" : ""} ${index === pomodoro.round - 1 ? "is-new" : ""}"></span>`).join("")}
        </div>
        <p class="moment-focused"><b>${escapeHtml(formatHours(focused))}</b> focused</p>
        ${renderCardVoice()}
        <div class="moment-gap"></div>
      </section>
      <div class="interrupt-actions">
        <button class="primary" type="button" data-action="dismiss-moment">Got it</button>
      </div>
    </main>
  `;
}

function renderDistractionOverlay(current: CurrentSession): string {
  const phone = distractionLatchKey === PHONE_LATCH;
  const name = distractionLatchLabel || distractionLabel(current);
  return `
    <main class="overlay-shell overlay-interrupt">
      <section class="state-slab interrupt-alert">
        <p class="interrupt-kicker">${phone ? "Phone or watch in view" : "Distraction"}</p>
        <h2>${phone ? "Your phone or watch is out." : `You opened ${escapeHtml(name)}.`}</h2>
        ${renderCardVoice()}
        <div class="interrupt-task">
          <strong>${escapeHtml(current.goal)}</strong>
          <span><span class="interrupt-time">${liveTimer(current).label}</span> left</span>
        </div>
      </section>
      <div class="interrupt-actions ${phone ? "" : "is-pair"}">
        ${phone ? "" : `<button type="button" data-action="allow-session" title="Allowed until this session ends">Allow once</button>`}
        <button class="primary" type="button" data-action="dismiss-distraction">Back to my task</button>
      </div>
    </main>
  `;
}

function renderCardVoice(): string {
  return cardVoice.voice ? renderVoiceRow(cardVoice.voice, cardVoice.lines) : "";
}

/** The voice's row: an orb that is the play button, with bars while it speaks, and the line
 *  under the speaker's name. Chosen but not started, the name shows and the line holds its
 *  place unseen. Sized for its line, or held at `lines` lines of text (cut with "…"). */
export function renderVoiceRow(voice: NudgeVoice, lines = 0): string {
  const speaking = voice.speaking;
  const orb = voice.pending ? "disabled" : `data-action="${speaking ? "nudge-stop" : "nudge-replay"}" aria-label="${speaking ? "Stop" : "Play the line again"}"`;
  const who = voice.pending ? "" : voice.failed ? " couldn't play this line" : speaking ? " is speaking" : " said";
  return `
    <div class="interrupt-voice ${speaking ? "is-speaking" : ""} ${voice.pending ? "is-pending" : ""} ${lines ? "is-held" : ""}" ${lines ? `style="--lines: ${lines}"` : ""}>
      <button class="voice-orb" type="button" ${orb}>
        <span class="voice-orb-core">
          <svg class="voice-orb-play" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 1v10L11 6z" fill="currentColor"/></svg>
          <span class="voice-orb-bars" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
        </span>
      </button>
      <div class="interrupt-voice-text">
        <p class="interrupt-voice-who">${escapeHtml(voice.voice)}${who}</p>
        <p class="interrupt-voice-line">“${escapeHtml(voice.line)}”</p>
      </div>
    </div>
  `;
}

/** Mute, and "Add YouTube to distractions" for what is in front: only while the session is
 *  watching something. A break judges nothing, so these stay out of it. */
function renderOverlayWatchControls(current: CurrentSession, held: boolean, nudgesMuted: boolean): string {
  const focus = current.focus;
  const name = focus ? focus.activity.label : "";
  const addable = Boolean(focus && focus.markable && !focus.distracting) && !held;
  const why = held
    ? "Paused: nothing is being watched."
    : !focus
      ? "Nothing in front yet."
      : focus.distracting
        ? `${name} is already a distraction.`
        : `${name} can't be a distraction on its own.`;
  return `
    <label class="overlay-mute">
      <span>Mute for 5 min</span>
      ${toggle("overlay-snooze", nudgesMuted, "Mute reminders for 5 minutes", held)}
    </label>
    <div class="overlay-marks">
      ${
        addable
          ? `<button class="mark-distraction" type="button" data-action="mark-distracting">Add ${escapeHtml(name)} to distractions</button>`
          : `<p class="overlay-why">${escapeHtml(why)}</p>`
      }
    </div>
  `;
}

function distractionLabel(current: CurrentSession): string {
  return current.focus?.activity.label || "This app";
}

/** The phone outranks the window in front, in the popup as in the timeline. */
const PHONE_LATCH = "phone|phone";

function distractionIdentity(current: CurrentSession): string {
  if (current.camera.phone) {
    return PHONE_LATCH;
  }
  const activity = current.focus?.activity;
  return `${activity?.kind ?? ""}|${activity?.key ?? ""}`;
}

export function distractionIsActive(): boolean {
  return distractionLatchKey !== "" && distractionDismissedFor !== distractionLatchKey;
}

function clearLatch(): void {
  distractionLatchKey = "";
  distractionLatchLabel = "";
  distractionLatchRule = null;
}

/** Closes the card for its own distraction, which may no longer be the one in front. */
function closeCard(): void {
  const live = snapshot?.current;
  distractionDismissedFor = distractionLatchKey || (live ? distractionIdentity(live) : "");
  dismissedAtNudges = live?.metrics.nudges ?? 0;
  clearLatch();
  overlayMoreOpen = false;
}

/** The app took the window down before and wants it back, so the page asks for it again. */
export function windowWanted(sessionBegan: boolean): void {
  lastOverlayFit = "";
  if (sessionBegan) {
    forgetSession();
  }
}

/** Nothing carries into the next session: not the card, the open More menu, a Back to my task or
 *  a Got it (without History every session has the id 0). */
function forgetSession(): void {
  quitAsked = false;
  overlayMoreOpen = false;
  distractionDismissedFor = "";
  momentKey = "";
  momentDismissed = "";
  clearLatch();
}

function updateDistractionLatch(current: CurrentSession | null): void {
  if (!current) {
    forgetSession();
  }
  if (!current || current.status !== "active") {
    clearLatch();
    return;
  }
  // Dismissed but still there at the next reminder: that reminder has its card too.
  if (current.metrics.nudges > dismissedAtNudges) {
    distractionDismissedFor = "";
  }
  // Allowed in the main window while its card is up: with Supervisor in front nothing new is
  // judged, and the last reading still says distracted.
  const latched = distractionLatchRule;
  if (latched && current.exceptions.some((rule) => sameRule(rule, latched))) {
    closeCard();
  }
  const key = distractionIdentity(current);
  if (current.camera.phone) {
    // Shown past the strictness grace; a dismissal lasts until the next reminder or the phone is put down.
    if (current.camera.phone_distracted && distractionDismissedFor !== key) {
      if (distractionLatchKey !== key) {
        distractionLatchedAt = Date.now();
      }
      distractionLatchKey = key;
      distractionLatchLabel = "Your phone or watch";
      distractionLatchRule = null;
    }
    return;
  }
  if (distractionLatchKey === PHONE_LATCH || distractionDismissedFor === PHONE_LATCH) {
    clearLatch();
    distractionDismissedFor = "";
  }
  const focus = current.focus;
  if (!focus) {
    return;
  }
  // A dismissal ends once anything else is in front, card or not, so this one again gets its card.
  if (distractionDismissedFor && distractionDismissedFor !== key) {
    distractionDismissedFor = "";
  }
  if (focus.interrupt) {
    if (distractionDismissedFor !== key) {
      if (distractionLatchKey !== key) {
        distractionLatchedAt = Date.now();
      }
      distractionLatchKey = key;
      distractionLatchLabel = distractionLabel(current);
      distractionLatchRule = focus.matched_rule;
    }
    return;
  }
  if (focus.state === "focused" || focus.state === "idle") {
    clearLatch();
    distractionDismissedFor = "";
  }
}

/** Whether render may draw what renderOverlay just made. Moving between the corner and a card,
 *  a window in view goes out of view first, then render runs again and draws: drawn first, one
 *  screen frame showed the card cut off in the corner window, or the timer in the card's. */
export function overlayMayDraw(): boolean {
  if (movingOut === "pending") {
    return false;
  }
  if (overlayPlacement !== drawnPlacement && movingOut === "") {
    movingOut = "pending";
    void invoke("cloak_status_window")
      .catch(() => undefined)
      .then(() => {
        movingOut = "done";
        render();
      });
    return false;
  }
  if (movingOut === "done") {
    // Out of view: the next fit must ask for its place, or the window waits on the fallback.
    movingOut = "";
    lastOverlayFit = "";
  }
  drawnPlacement = overlayPlacement;
  return true;
}

/** After every redraw of the timer window's page (main.ts's render). */
export function syncOverlayPlacement(): void {
  holdCardVoiceLines();
  fitOverlayWindow();
}

/** The card's row just drew sized for its first line: how many lines of text that took. */
function holdCardVoiceLines(): void {
  const line = document.querySelector<HTMLElement>(".interrupt-voice-line");
  if (line && cardVoice.voice && !cardVoice.lines) {
    cardVoice.lines = Math.round(line.offsetHeight / parseFloat(getComputedStyle(line).lineHeight));
  }
}

/** The window takes the size of what the page just drew, measured now: the shell has its
 *  placement's width in CSS, so its height doesn't wait on the window's width. The setting and
 *  the session are in the key because they decide whether the corner timer shows at all. */
function fitOverlayWindow(): void {
  const shell = document.querySelector<HTMLElement>(".overlay-shell");
  if (!shell) {
    return;
  }
  const { width, height } = shell.getBoundingClientRect();
  const center = drawnPlacement === "interrupt";
  const size = { width: Math.round(width), height: Math.ceil(height) };
  const key = [size.width, size.height, center, settings.status_window_enabled, Boolean(snapshot?.current)].join();
  if (key === lastOverlayFit) {
    return;
  }
  lastOverlayFit = key;
  // Whether the page will be resized: then it waits for that before it says it drew.
  const resized = Math.abs(innerWidth - size.width) > 3 || Math.abs(innerHeight - size.height) > 3;
  const before = [innerWidth, innerHeight].join();
  invoke<number>("set_status_window_size", { ...size, center })
    .then((request) => {
      if (request) {
        revealWhenDrawn(request, resized ? before : "");
      }
    })
    .catch((error) => {
      lastOverlayFit = "";
      setLastError(errorText(error));
    });
}

/** The window doesn't show the page's new size yet: it does once a frame at that size has been
 *  drawn, two animation frames after the page is no longer at its old size (`before`). */
function revealWhenDrawn(request: number, before: string): void {
  const until = performance.now() + 300;
  const check = () => {
    if ([innerWidth, innerHeight].join() === before && performance.now() < until) {
      requestAnimationFrame(check);
      return;
    }
    requestAnimationFrame(() => requestAnimationFrame(() => void invoke("reveal_status_window", { request })));
  };
  requestAnimationFrame(check);
}

function renderOverlayProgress(current: CurrentSession): string {
  const { label, percent } = liveTimer(current);
  return `
    ${current.pomodoro ? renderRoundDots(current.pomodoro) : ""}
    <div class="overlay-progress">
      <span>${label} left</span>
      <div class="progress" aria-label="Session progress"><span style="width: ${percent}%"></span></div>
    </div>
  `;
}

export async function overlayAction(action: string): Promise<void> {
  if (action === "nudge-stop" || action === "nudge-replay") {
    void emit("nudge-control", action === "nudge-stop" ? "stop" : "replay");
    return;
  }

  if (action === "dismiss-moment") {
    momentDismissed = momentKey;
    render();
    return;
  }

  if (action === "dismiss-distraction" || action === "allow-session") {
    // In the practice the card is the lesson: either answer ends it and brings Supervisor
    // back, where Getting started shows its last step.
    if (snapshot?.current?.practice) {
      await invokeSnapshot("finish_practice", undefined, false);
      return;
    }
  }

  if (action === "dismiss-distraction") {
    closeCard();
    render();
    return;
  }

  if (action === "allow-session") {
    const live = snapshot?.current;
    // The card's own distraction, which may no longer be the one in front.
    const label = distractionLatchLabel || live?.focus?.activity.label || "";
    const rule = distractionLatchRule;
    const latch = [distractionDismissedFor, distractionLatchKey, distractionLatchLabel, distractionLatchRule] as const;
    closeCard();
    if (await invokeSnapshot("allow_current_for_session", { rule })) {
      showFeedback(`${label || "This window"} is allowed for this session`);
    } else {
      // Nothing was allowed: the card comes back, and the sentence replaces the raw error.
      [distractionDismissedFor, distractionLatchKey, distractionLatchLabel, distractionLatchRule] = latch;
      setLastError(`Couldn't allow ${label || "it"}. Reminders will continue.`);
      render();
    }
    return;
  }

  if (action === "toggle-overlay-more") {
    overlayMoreOpen = !overlayMoreOpen;
    paintOverlayMore();
    return;
  }

  if (action === "pin-window" || action === "unpin-window") {
    const enabled = action === "pin-window";
    if (await invokeSnapshot("set_status_window_on_top", { enabled }, false)) {
      showFeedback(enabled ? "Window pinned" : "Window unpinned");
    }
    return;
  }
}
