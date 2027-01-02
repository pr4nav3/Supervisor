import { invoke } from "@tauri-apps/api/core";
import { emit } from "@tauri-apps/api/event";
import type {
  AppRule, CurrentSession, NudgeVoice, PhraseMoment, PomodoroStatus, RecapApp,
  SessionReport, SessionSummary,
} from "../core/types";
import { formatDuration, formatHours, formatSpan, monthLabel, roundOverMuted, STREAK_DAY_SECONDS } from "../core/format";
import { attr, composing, confirmModal, errorText, escapeHtml, modal, modalHead, showFeedback, showProblem } from "../core/dom";
import {
  clearLastError, draft, history, knownHistoryIds, lastSessionId, setAppNames, setSiteNames,
  snapshot,
} from "../core/state";
import { invokeSnapshot, paintSlot, refreshHistory } from "../core/shell";
import { CAMERA_DOWN_COPY, cameraDown, webcamError } from "./webcam";
import { renderVoiceRow } from "./overlay";
import {
  onboardingVisible, practiceQuietUntil, renderAccessNotice, renderOnboardingLine,
  renderUnreadableBrowserNotice,
} from "./firstRun";
import {
  chipContent, type Distraction, distractions, renderRuleManager, sameRule, savePendingRule,
  setPermanentRules, setRuleEditor,
} from "./rules";
import { preflightOpen, renderPreflightModal } from "./preflight";
import { lastNudgeVoice, nudgeAudio, playLine, readyClips, selectedNudgeClip, selectedVoice } from "./voice";
import { FOCUSED_HINT, openHistoryReport, paintModalLayer, sessionReport } from "./history";
import {
  dailyNote, ensureDayCard, focusedStretches, renderCalendar, renderDayCard, renderHomeTip,
  setDayCardKey, streakDays, stripOffTask, stripOnTask,
} from "./home";

/** Quit (the tray, the Dock, the main window's X or Cmd-Q) was picked while a session runs. */
export let quitConfirmOpen = false;
export function setQuitConfirmOpen(value: boolean): void {
  quitConfirmOpen = value;
}
export let sessionRulesOpen = false;
export function setSessionRulesOpen(value: boolean): void {
  sessionRulesOpen = value;
}
/** "Any distractions here?" after a session: what it counted as work, each one tapped or renamed. */
interface ReviewItem extends RecapApp {
  distraction: boolean;
  renaming: boolean;
  name: string;
}
export let sessionReview: { id: number; items: ReviewItem[]; saving: boolean } | null = null;
export function setSessionReview(value: { id: number; items: ReviewItem[]; saving: boolean } | null): void {
  sessionReview = value;
}
/** The closing line that just played and the session it closed, shown over the report until
 *  clicked away. */
export let sessionOver: { voice: NudgeVoice; session: SessionSummary | null } | null = null;
export function setSessionOver(value: { voice: NudgeVoice; session: SessionSummary | null } | null): void {
  sessionOver = value;
}

export function renderSession(current: CurrentSession | null): string {
  if (!current) {
    void ensureDayCard();
    const note = dailyNote();
    const streak = streakDays();
    return `
      <section class="home-ready">
        <div class="home-grid">
          <article class="panel cal-card">
            <p class="eyebrow">Calendar · ${escapeHtml(monthLabel(new Date()))}</p>
            <div class="streak-line">
              <strong>${streak}</strong>
              <span>day streak</span>
            </div>
            <p class="streak-rule">${STREAK_DAY_SECONDS / 60} focused minutes a day keeps it going.</p>
            ${renderCalendar()}
          </article>
          <div class="home-side">
            ${onboardingVisible() ? renderOnboardingLine() : renderHomeTip()}
            <article class="panel quote-card">
              <p class="eyebrow">Daily note · ${escapeHtml(note.date)}</p>
              <blockquote>“${escapeHtml(note.text)}”</blockquote>
              <p class="quote-by">— ${escapeHtml(note.by)}</p>
            </article>
            <div id="day-card-slot" class="slot">${renderDayCard()}</div>
          </div>
        </div>
        <button class="primary start-watch-button" type="button" data-action="open-preflight">Start focus session</button>
      </section>
      <div id="preflight-layer">${preflightOpen ? renderPreflightModal() : ""}</div>
    `;
  }

  const timer = liveTimer(current);
  const { title, colour } = stateLook(current);
  const onBreak = isOnBreak(current);
  return `
    <section class="active-session-page">
      <div class="active-session-grid">
        <section class="state-slab active-state-card ${colour}">
          ${
            current.pomodoro
              ? `<div class="eyebrow-row"><p class="eyebrow">${escapeHtml(roundLabel(current.pomodoro))}</p>${renderRoundDots(current.pomodoro)}</div>`
              : `<p class="eyebrow">Current session</p>`
          }
          <h2 aria-live="polite">${escapeHtml(title)}</h2>
          <div class="active-goal">
            <span>Session goal</span>
            <strong>${escapeHtml(current.goal)}</strong>
          </div>
          <div class="active-timer">
            <strong>${timer.label}</strong>
            <span>${escapeHtml(timer.caption)}</span>
          </div>
          <div class="live-strip" role="img" aria-label="Session so far: what happened, then the time left">${liveStripRuns(current)}</div>
        </section>

        <div class="session-side">
        <section class="panel">
          <p class="eyebrow">So far</p>
          <div class="sofar-tiles">${renderSoFarTiles(current)}</div>
        </section>
        <aside class="panel session-rules-card">
          <p class="eyebrow">Distractions</p>
          ${onBreak ? `<p class="session-break-note">Don't count during a break.</p>` : renderSessionDistractions(current.exceptions)}
          ${renderAccessNotice(true)}
          ${renderUnreadableBrowserNotice(current.unreadable_browser)}
          ${cameraDown(current) ? `<section class="notice notice-access"><span>${escapeHtml(`${CAMERA_DOWN_COPY} ${webcamError}`.trim())}</span></section>` : ""}
          <button type="button" data-action="open-session-rules">Edit distractions</button>
        </aside>
        </div>
      </div>

      ${renderActiveSessionControls(current)}
    </section>
    <div id="session-rules-layer" class="slot">${sessionRulesOpen ? renderSessionRulesModal() : ""}</div>
  `;
}

/** A Pomodoro session between rounds: on its break, or waiting for the next round. */
export function isOnBreak(current: CurrentSession): boolean {
  return Boolean(current.pomodoro && current.pomodoro.phase !== "work");
}

/** "Round 2", or after a round "After round 2". */
function roundLabel(pomodoro: PomodoroStatus): string {
  return pomodoro.phase === "work" ? `Round ${pomodoro.round}` : `After round ${pomodoro.round}`;
}

/** Pause's place: Resume, or on a break "Start round 3". */
export function resumeLabel(current: CurrentSession): string {
  if (current.status !== "paused") {
    return "Pause";
  }
  return isOnBreak(current) && current.pomodoro ? `Start round ${current.pomodoro.round + 1}` : "Resume";
}

/** The big countdown and its bar: the session's time, or in a Pomodoro the current round or break. */
export function liveTimer(current: CurrentSession): { label: string; caption: string; percent: number } {
  const pomodoro = current.pomodoro;
  const left = pomodoro ? pomodoro.phase_remaining_seconds : current.remaining_seconds;
  const total = !pomodoro ? current.duration_seconds : pomodoro.phase === "work" ? pomodoro.work_seconds : pomodoro.break_seconds;
  const done = pomodoro ? total - left : current.elapsed_seconds;
  const caption = !pomodoro
    ? "Remaining"
    : pomodoro.phase === "work"
      ? pomodoro.round >= pomodoro.rounds ? "Until done" : "Until break"
      : pomodoro.phase === "break_over" ? `Until round ${pomodoro.round + 1} starts by itself` : `Until round ${pomodoro.round + 1}`;
  return { label: formatDuration(left), caption, percent: total ? Math.min(100, Math.round((done / total) * 100)) : 0 };
}

export function breakOverLine(pomodoro: PomodoroStatus): string {
  return `Round ${pomodoro.round + 1} starts by itself in ${formatDuration(pomodoro.phase_remaining_seconds)}, or now.`;
}

/** One dot per round. Finished ones take the colour opposite the slab (yellow on a round,
 *  green on a break), so they always stand out; the current round is ink. */
export function renderRoundDots(pomodoro: PomodoroStatus): string {
  const finished = pomodoro.phase === "work" ? pomodoro.round - 1 : pomodoro.round;
  return `<span class="round-dots" aria-label="${finished} of ${pomodoro.rounds} rounds finished">${Array.from(
    { length: pomodoro.rounds },
    (_, index) => `<i class="${index < finished ? "done" : index === finished && pomodoro.phase === "work" ? "now" : ""}"></i>`,
  ).join("")}</span>`;
}

/** The running session's saved spans (checkpointed every 15 s), fetched every few seconds
 *  while the Session tab shows it. */
let liveReport: SessionReport | null = null;
let liveReportFetchedAt = 0;
let liveReportFetch: Promise<SessionReport> | null = null;

/** Another session began, perhaps with a deleted one's id: what was read before isn't about it. */
export function forgetLiveReport(): void {
  liveReport = null;
  liveReportFetchedAt = 0;
  liveReportFetch = null;
}

/** The live bar and the So far numbers, repainted in place; a fresh report every 5 s, painted
 *  as it arrives. */
export function paintSoFar(current: CurrentSession): void {
  const strip = document.querySelector<HTMLElement>(".live-strip");
  if (!strip) {
    return;
  }
  strip.innerHTML = liveStripRuns(current);
  const tiles = document.querySelector<HTMLElement>(".sofar-tiles");
  if (tiles) {
    tiles.innerHTML = renderSoFarTiles(current);
  }
  if (liveReportFetch || Date.now() - liveReportFetchedAt < 5000) {
    return;
  }
  liveReportFetchedAt = Date.now();
  const asked = invoke<SessionReport>("get_session_report", { id: current.id });
  liveReportFetch = asked;
  void asked
    .then((report) => {
      if (liveReportFetch !== asked) {
        return;
      }
      liveReport = report;
      const now = snapshot?.current;
      if (now?.id === report.id) {
        paintSoFar(now);
      }
    })
    .catch(() => {})
    .finally(() => {
      if (liveReportFetch === asked) {
        liveReportFetch = null;
      }
    });
}

/** What each span was, for the live bar: work, a distraction, away; a pause draws nothing. */
function liveSpanClass(state: string): string {
  if (stripOnTask(state)) {
    return "strip-on";
  }
  if (stripOffTask(state)) {
    return "strip-off";
  }
  return state === "idle" || state === "unknown" ? "strip-away" : "";
}

/** The bar spans the whole session: filled up to now with what happened, empty for the time
 *  left. The newest saved span runs on to now, since the last checkpoint can be 15 s old. */
function liveStripRuns(current: CurrentSession): string {
  const total = Math.max(1, current.duration_seconds);
  const spans = liveReport?.id === current.id ? liveReport.spans : [];
  const runs: { cls: string; from: number; to: number }[] = [];
  for (const span of spans) {
    const cls = liveSpanClass(span.state);
    const from = span.started_offset_seconds;
    const to = from + span.seconds;
    const last = runs[runs.length - 1];
    if (last && last.cls === cls && from - last.to < 2) {
      last.to = to;
    } else if (cls) {
      runs.push({ cls, from, to });
    }
  }
  const last = runs[runs.length - 1];
  if (last && current.elapsed_seconds > last.to) {
    last.to = current.elapsed_seconds;
  }
  const pct = (seconds: number) => Math.min(100, (Math.max(0, seconds) / total) * 100);
  return runs
    .map((run) => `<i class="${run.cls}" style="left: ${pct(run.from).toFixed(2)}%; width: ${(pct(run.to) - pct(run.from)).toFixed(2)}%"></i>`)
    .join("");
}

/** Focused so far, the longest unbroken stretch, and nudges: the report's numbers, live. */
function renderSoFarTiles(current: CurrentSession): string {
  const spans = liveReport?.id === current.id ? liveReport.spans : [];
  const longest = Math.max(0, ...focusedStretches(spans));
  const tile = (label: string, value: string, title: string) =>
    `<div class="sofar-tile" title="${attr(title)}"><span>${label}</span><strong>${escapeHtml(value)}</strong></div>`;
  return [
    tile("Focused", formatSpan(current.metrics.focused_seconds), FOCUSED_HINT),
    tile("Longest", formatSpan(longest), "Longest unbroken run of work"),
    tile("Reminders", String(current.metrics.nudges), "Times Supervisor spoke up"),
  ].join("");
}

/** Whether a chip shows as allowed: every rule behind it is. Clicking a chip allows its website and app
 *  together, or counts both again; the reminder card's Allow once allows only what was in front, so a
 *  chip with one part allowed is not shown as allowed. */
export function groupAllowed(group: Distraction, exceptions: AppRule[]): boolean {
  return group.rules.every((rule) => exceptions.some((exception) => sameRule(exception, rule)));
}

/** The distractions, with the ones allowed for this session struck through. */
function renderSessionDistractions(exceptions: AppRule[]): string {
  const groups = distractions();
  if (groups.length === 0) {
    return `<div class="chips session-rule-chips"><span class="no-session-rules">Nothing on the list yet.</span></div>`;
  }
  // Six fit the card, whatever the list holds; the rest are behind Edit distractions. Nothing here
  // moves when a chip is allowed or counted again; an allowed chip past the six is named in the
  // line below, and its allowance ends with the session.
  const isAllowed = (group: Distraction) => groupAllowed(group, exceptions);
  const shown = groups.slice(0, 6);
  const hidden = groups.length - shown.length;
  const chips = shown
    .map((group, index) => allowChip(group, index, isAllowed(group), "toggle-session-exception", false))
    .concat(hidden > 0 ? [`<span class="session-rule-more" aria-label="${hidden} more">…</span>`] : [])
    .join("");
  const allowed = groups.filter(isAllowed).map((group) => group.name);
  return `
    <div class="chips session-rule-chips">${chips}</div>
    ${allowed.length ? `<p class="session-allowed">Allowed once: ${escapeHtml(allowed.length > 3 ? `${allowed.length} distractions` : allowed.join(", "))}</p>` : ""}
  `;
}

/** A distraction chip that allows it once, or takes that back. `index` is its place in `distractions()`.
 *  The live card shows names only (`icons` false); the website and app marks are in Edit distractions. */
export function allowChip(group: Distraction, index: number, allowed: boolean, action: string, icons = true): string {
  return `<button type="button" class="rule-chip rule-chip-distracting ${allowed ? "is-allowed" : ""}" data-action="${action}" data-rule-index="${index}" aria-pressed="${allowed}" title="${attr(allowed ? "Allowed once. Click to count it as a distraction again." : "Click to allow it once, for this session.")}">${icons ? chipContent(group) : escapeHtml(group.name)}</button>`;
}

/** Pause, mute and end, so a session can be driven from here when the session timer is off. */
function renderActiveSessionControls(current: CurrentSession): string {
  const held = current.status === "paused";
  const muted = current.status === "snoozed";
  return `
    <div class="active-session-controls">
      <button class="${held ? "primary" : "overlay-pause"}" type="button" data-action="${held ? "resume" : "pause"}">${escapeHtml(resumeLabel(current))}</button>
      <button type="button" data-action="toggle-mute" ${held ? "disabled" : ""} aria-pressed="${muted}">${muted ? "Unmute" : "Mute 5 min"}</button>
      <button class="danger" type="button" data-action="stop">End session</button>
    </div>
  `;
}

function renderSessionReview(review: { items: ReviewItem[]; saving: boolean }): string {
  const marked = review.items.filter((item) => item.distraction).length;
  const chips = review.items
    .map((item, index) => {
      const main = item.renaming
        ? `<input class="review-name" data-review-name="${index}" maxlength="60" spellcheck="false" value="${attr(item.name)}" aria-label="New name for ${attr(item.label)}" />`
        : `<button class="review-toggle" type="button" data-review-toggle="${index}" aria-pressed="${item.distraction}">
            <span>${escapeHtml(item.name)}${item.name !== item.label ? `<small>was ${escapeHtml(item.label)}</small>` : ""}</span>
            <small>${escapeHtml(formatHours(item.seconds))}</small>
          </button>`;
      return `<div class="review-chip ${item.distraction ? "is-distraction" : ""}">${main}<button class="review-rename" type="button" data-review-rename="${index}">${item.renaming ? "Save" : "Rename"}</button></div>`;
    })
    .join("");
  return modal("review-panel", "review-title", `
        <p class="eyebrow">Session done</p>
        <h2 id="review-title">Any distractions here?</h2>
        <p class="review-intro">These counted as work. Click any that weren't.</p>
        <div class="review-chips">${chips}</div>
        <div class="review-foot">
          <button class="review-later" type="button" data-action="review-later">Skip</button>
          <button class="${marked ? "danger" : "primary"}" type="button" data-action="review-save" ${review.saving ? "disabled" : ""}>${marked ? `Add ${marked} to distractions` : "All work"}</button>
        </div>
      `);
}

/** Pressing anything but Escape or Skip keeps a name being typed, as its Save would. */
function keepTypedName(review: { items: ReviewItem[] }, root: ParentNode): void {
  root.querySelectorAll<HTMLInputElement>("[data-review-name]").forEach((input) => {
    const open = review.items[Number(input.dataset.reviewName)];
    open.name = input.value.trim() || open.label;
    open.renaming = false;
  });
}

/** Renames first, then the answers: the distractions go on the list and count in this session. */
async function saveSessionReview(): Promise<void> {
  const review = sessionReview;
  if (!review || review.saving) {
    return;
  }
  review.saving = true;
  keepTypedName(review, document);
  try {
    for (const item of review.items.filter((item) => item.name !== item.label)) {
      if (item.kind === "website") {
        setSiteNames(await invoke<Record<string, string>>("set_site_name", { key: item.key, name: item.name }));
      } else {
        setAppNames(await invoke<Record<string, string>>("set_app_name", { key: item.key, name: item.name }));
      }
    }
    const saved = await invoke<AppRule[]>("review_session", {
      id: review.id,
      distractions: review.items
        .filter((item) => item.distraction)
        .map((item) => ({ target: item.kind === "website" ? "website" : "app", value: item.key })),
      work: review.items.filter((item) => !item.distraction).map((item) => item.key),
    });
    setPermanentRules(saved);
    sessionReview = null;
    setDayCardKey("");
    await refreshHistory();
    await openHistoryReport(review.id);
  } catch (error) {
    review.saving = false;
    showProblem(errorText(error));
    paintReviewLayer();
  }
}

export function bindSessionReview(root: ParentNode): void {
  const review = sessionReview;
  if (!review) {
    return;
  }
  root.querySelectorAll<HTMLButtonElement>("[data-review-toggle]").forEach((button) => {
    button.addEventListener("click", () => {
      keepTypedName(review, root);
      const item = review.items[Number(button.dataset.reviewToggle)];
      item.distraction = !item.distraction;
      paintReviewLayer();
    });
  });
  const finishRename = (item: ReviewItem, input: HTMLInputElement | null, keep: boolean) => {
    if (keep && input) {
      item.name = input.value.trim() || item.label;
    }
    item.renaming = false;
    paintReviewLayer();
  };
  root.querySelectorAll<HTMLButtonElement>("[data-review-rename]").forEach((button) => {
    button.addEventListener("click", () => {
      const index = Number(button.dataset.reviewRename);
      const item = review.items[index];
      if (item.renaming) {
        finishRename(item, root.querySelector<HTMLInputElement>(`[data-review-name="${index}"]`), true);
        return;
      }
      keepTypedName(review, root);
      item.renaming = true;
      paintReviewLayer();
      root.querySelector<HTMLInputElement>(`[data-review-name="${index}"]`)?.select();
    });
  });
  root.querySelectorAll<HTMLInputElement>("[data-review-name]").forEach((input) => {
    const item = review.items[Number(input.dataset.reviewName)];
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !composing(event)) {
        event.preventDefault();
        finishRename(item, input, true);
      } else if (event.key === "Escape") {
        // Escape drops the rename, not the popup behind it.
        event.preventDefault();
        event.stopPropagation();
        finishRename(item, null, false);
      }
    });
  });
}

function renderSessionRulesModal(): string {
  return modal("session-rules-panel", "session-rules-title", `
        ${modalHead("modal-head", "session-rules-title", "CURRENT SESSION", "Edit distractions", "close-session-rules", "Done")}
        ${renderRuleManager("")}
      `);
}

export function renderQuitConfirm(): string {
  if (!quitConfirmOpen) {
    return "";
  }
  const body = "<p>The session so far is saved to History.</p>";
  return confirmModal("quit-confirm-title", "QUIT", "End this session and quit?", body, ["cancel-quit", "Cancel"], ["confirm-quit", "End and quit"]);
}

/** Session done (yellow, the round-over card's shape): the session's title and focused time,
 *  the voice with its orb, and one button to the report under it. */
export function renderSessionOver(): string {
  if (!sessionOver) {
    return "";
  }
  const { voice, session } = sessionOver;
  return `
    <div class="modal-backdrop session-over-backdrop" role="presentation">
      <section class="modal-panel session-over-card" role="dialog" aria-modal="true" aria-labelledby="session-over-title">
        <section class="state-slab interrupt-alert moment-round-over">
          <h2 class="moment-title" id="session-over-title">Session done.</h2>
          ${session ? `<p class="moment-goal">${escapeHtml(session.goal)}</p>
          <p class="moment-focused"><b>${escapeHtml(formatHours(session.focus_seconds))}</b> focused</p>` : ""}
          ${renderVoiceRow(voice)}
          <div class="moment-gap"></div>
        </section>
        <div class="interrupt-actions moment-actions">
          <button class="primary" type="button" data-action="close-session-over">See how it went</button>
        </div>
      </section>
    </div>
  `;
}

export function renderReviewLayer(): string {
  return sessionReview && sessionReview.id === sessionReport?.id ? renderSessionReview(sessionReview) : "";
}

function paintReviewLayer(): void {
  paintSlot("review-layer", renderReviewLayer());
}

export function paintSessionRulesLayer(): void {
  paintSlot("session-rules-layer", sessionRulesOpen ? renderSessionRulesModal() : "");
}

export function statusChip(current: CurrentSession): string {
  if (isOnBreak(current)) {
    return "BREAK";
  }

  if (current.status === "paused") {
    return "PAUSED";
  }

  if (current.status === "snoozed") {
    return "MUTED";
  }

  return current.focus?.interrupt ? "PAY ATTENTION" : "LIVE";
}

/** What the session is doing, as its slab says it: the headline and the class that colours it. */
export function stateLook(current: CurrentSession | null): { title: string; colour: string } {
  if (!current) {
    return { title: "Ready", colour: "state-ready" };
  }
  if (isOnBreak(current)) {
    return { title: current.pomodoro?.phase === "break_over" ? "Break over" : "Break", colour: "state-break" };
  }
  if (current.status === "paused") {
    return { title: "Paused", colour: "state-paused" };
  }
  if (current.camera.phone) {
    return current.camera.phone_distracted
      ? { title: "Phone or watch out", colour: "state-distracted" }
      : { title: "Phone or watch in view", colour: "state-suspicious" };
  }
  // Looking at Supervisor: the place the user came from keeps its clock held, and this time
  // is work, so the headline must not still say Distracted.
  const state = current.focus?.state;
  if (current.supervisor_in_front && state !== "idle") {
    return { title: "On task", colour: "state-focused" };
  }
  const titles: Record<string, string> = { focused: "On task", suspicious: "Distraction open", distracted: "Distracted", idle: "Away" };
  return { title: titles[state ?? ""] ?? "Watching", colour: `state-${state ?? "waiting"}` };
}

export async function playNudge(current: CurrentSession | null): Promise<void> {
  if (!current || current.status !== "active" || draft.voiceId === "none") {
    return;
  }
  await playLine(selectedNudgeClip(current.metrics.nudges, current.camera.phone), "nudge");
}

/** A Pomodoro round ended: a round-over line. A break ending plays nothing: the green card and
 *  its button say it, and the user did nothing to be corrected. Breaks are pauses, so the round
 *  line plays whatever the session's status. */
export async function playMoment(phase: string): Promise<void> {
  // Mute means silence: the card still shows the moment.
  if (phase === "break_over" || roundOverMuted(snapshot?.current)) {
    return;
  }
  // The round just finished takes the next line; moments also count break ends.
  const round = snapshot?.current?.pomodoro?.round ?? 1;
  await playMomentLine("roundover", round - 1);
}

/** A session ended: a closing line, taking turns by the session's id. The card shows the
 *  session's numbers only when History's newest entry is that session (a failed save leaves
 *  the previous one on top, and its numbers would be the wrong ones). */
export async function playSessionOver(): Promise<void> {
  if (Date.now() < practiceQuietUntil) {
    return;
  }
  // Headphones can take seconds to wake. A card that comes after the user has gone on, perhaps to
  // the next session, would take what they type and press. The second half of a double click on
  // End session isn't going on.
  let movedOn = false;
  const onPress = (event: MouseEvent | KeyboardEvent) => {
    movedOn ||= event.type === "keydown" || event.detail < 2;
  };
  window.addEventListener("mousedown", onPress, true);
  window.addEventListener("keydown", onPress, true);
  const played = await playMomentLine("sessionover", lastSessionId);
  window.removeEventListener("mousedown", onPress, true);
  window.removeEventListener("keydown", onPress, true);
  if (played && lastNudgeVoice?.line && !movedOn) {
    const ended = history[0]?.id === lastSessionId ? history[0] : null;
    sessionOver = { voice: { ...lastNudgeVoice, speaking: !nudgeAudio?.paused }, session: ended };
    paintModalLayer();
  }
}

/** The `turn`th ready line the voice's personality has for a moment, if any. True if it played. */
async function playMomentLine(moment: PhraseMoment, turn: number): Promise<boolean> {
  if (draft.voiceId === "none") {
    return false;
  }
  const ready = readyClips(selectedVoice(), moment);
  return playLine(ready.length ? ready[turn % ready.length] : null, moment);
}

export async function sessionAction(action: string, source?: HTMLElement): Promise<void> {
  if (action === "toggle-session-exception" && source) {
    const group = distractions()[Number(source.dataset.ruleIndex)];
    const current = snapshot?.current;
    if (!group || !current) {
      return;
    }
    // The chip's website and app go together; each rule's allowance is set on its own.
    const allowed = !groupAllowed(group, current.exceptions);
    for (const rule of group.rules) {
      if (!(await invokeSnapshot("set_session_exception", { rule, allowed }))) {
        return;
      }
    }
    showFeedback(allowed ? `${group.name} allowed for this session` : `${group.name} counts again`);
    return;
  }

  if (action === "open-session-rules") {
    if (snapshot?.current) {
      sessionRulesOpen = true;
      setRuleEditor(null);
      paintSessionRulesLayer();
    }
    return;
  }

  if (action === "close-session-rules") {
    if (!(await savePendingRule())) {
      return;
    }
    clearLastError();
    sessionRulesOpen = false;
    paintSessionRulesLayer();
    return;
  }

  if (action === "toggle-mute") {
    const mute = snapshot?.current?.status !== "snoozed";
    if (await invokeSnapshot(mute ? "snooze_session" : "resume_session")) {
      showFeedback(mute ? "Reminders muted for 5 minutes" : "Reminders back on");
    }
    return;
  }

  if (action === "review-save") {
    await saveSessionReview();
    return;
  }
  if (action === "close-session-over") {
    clearLastError();
    sessionOver = null;
    const ended = history[0];
    // A session that couldn't be saved leaves the one before it on top.
    if (ended?.id === lastSessionId && !snapshot?.current && sessionReport?.id !== ended.id) {
      await openHistoryReport(ended.id, !knownHistoryIds.has(ended.id));
      return;
    }
    paintModalLayer();
    return;
  }
  if (action === "cancel-quit") {
    clearLastError();
    void emit("quit-question", false);
    quitConfirmOpen = false;
    paintModalLayer();
    return;
  }
  if (action === "confirm-quit") {
    await invoke("quit_app");
    return;
  }
  if (action === "review-later") {
    // Nothing saved: the same apps come up after the next session.
    sessionReview = null;
    paintReviewLayer();
    return;
  }

  if (action === "mark-distracting") {
    const focus = snapshot?.current?.focus;
    if (!focus) {
      return;
    }
    const { kind, key, label } = focus.activity;
    if (!focus.markable || kind === "other_websites") {
      showProblem(
        kind === "app"
          ? "A browser can't be a distraction on its own. Mark the website instead."
          : `${label} can't be marked. Mark a website or an app.`,
      );
      return;
    }
    // What the button named, which may no longer be the one in front.
    const rule: AppRule = { target: kind, value: key };
    if (await invokeSnapshot("flag_current_distracting", { rule }, false)) {
      showFeedback(`${label} added to distractions`);
    }
    return;
  }

  const commands: Record<string, string> = {
    pause: "pause_session",
    resume: "resume_session",
    stop: "stop_session",
  };
  const command = commands[action];
  if (command) {
    await invokeSnapshot(command);
  }
}
