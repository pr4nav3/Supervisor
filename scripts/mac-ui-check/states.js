// Loads every app state in an iframe (same origin) and measures it. Same code runs in
// WebKit (webkit-eval) and Chromium (browser pane); the outputs are diffed.
const W = typeof STATE_WIDTH !== "undefined" ? STATE_WIDTH : 920;
const H = typeof STATE_HEIGHT !== "undefined" ? STATE_HEIGHT : 760;
const M = "http://127.0.0.1:1420/scripts/mac-ui-check/mock.html";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const click = (d, sel) => { const el = d.querySelector(sel); if (!el) throw new Error("missing " + sel); el.click(); };
const tab = (d, name) => click(d, `[data-tab="${name}"]`);
// Next draws the next step a moment after the click.
const toPractice = async (d) => {
  click(d, '[data-action="onboard-show"]'); await sleep(300);
  for (let i = 0; !d.querySelector('[data-action="first-run-practice"]'); i++) { if (i === 6) throw new Error("no practice step"); click(d, '[data-action="first-run-next"]'); await sleep(300); }
};
const tag = (el) => `${el.tagName.toLowerCase()}${el.classList.length ? "." + [...el.classList].join(".") : ""}`;
// Blocks that stand one under the other: what is above, with all it holds, ends before the
// next begins. Popups and whatever else lies over the page on purpose are out of its flow.
const overlapsIn = (d) => {
  const w = d.defaultView;
  const flow = (el) => [...el.children].flatMap((c) => {
    const k = w.getComputedStyle(c);
    if (k.display === "contents") return flow(c);
    return /static|relative/.test(k.position) && !/^(none|inline)$/.test(k.display) && k.visibility === "visible" && c.getBoundingClientRect().height > 0 ? [c] : [];
  });
  const held = new Map();
  const boxes = (el) => {
    if (!held.has(el)) held.set(el, [el.getBoundingClientRect(), ...(w.getComputedStyle(el).overflowY === "visible" && el.tagName !== "svg" ? flow(el).flatMap(boxes) : [])]);
    return held.get(el);
  };
  const beside = (a, b) => a.right <= b.left + 1 || b.right <= a.left + 1;
  // Two faces put in one grid cell (a flip tile) share their place on purpose.
  const cell = (el) => { const k = w.getComputedStyle(el); return `${k.gridRowStart} ${k.gridColumnStart}`; };
  const overlaps = [];
  for (const parent of d.querySelectorAll("body, body *:not(svg, svg *)")) {
    const blocks = flow(parent);
    for (const above of blocks) for (const below of blocks) {
      const a = above.getBoundingClientRect(), b = below.getBoundingClientRect();
      if (b.top <= a.top + 1 || beside(a, b) || (cell(above) === cell(below) && !cell(above).includes("auto"))) continue;
      const over = Math.max(...boxes(above).filter((r) => !beside(r, b)).map((r) => r.bottom)) - b.top;
      if (over > 1) overlaps.push(`${tag(above)} runs ${Math.round(over)}px into ${tag(below)}`);
    }
  }
  return [...new Set(overlaps)];
};
const narrow = async (d, by, step, open) => {
  const w = d.defaultView, { style } = w.frameElement, frame = () => new Promise((r) => w.requestAnimationFrame(r));
  style.width = `${W + by}px`; await sleep(300);
  await open(); await sleep(300);
  for (let to = W + by - step; to >= W; to -= step) { style.width = `${to}px`; await frame(); }
  await frame();
  const over = overlapsIn(d);
  if (over.length) throw new Error(`as the window gets narrower ${over.join(", ")}`);
};
const narrowVoice = (d, step) => narrow(d, 80, step, async () => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); });
// The row of voices grows by its scrollbar, and the page with it: the cards keep their height, with
// their buttons inside, and the next block stays as far below.
const cardsHold = (d, when) => {
  const at = (el) => el.getBoundingClientRect(), row = d.querySelector(".voice-roster-panel .voice-list");
  for (const foot of row.querySelectorAll(".voice-card-foot")) if (at(foot).bottom > at(foot.closest(".voice-card")).bottom - 10) throw new Error(`a voice card's buttons cross its edge ${when}`);
  const gap = at(d.querySelector(".voice-tiles")).top - at(d.querySelector(".voice-roster-panel")).bottom;
  if (Math.abs(gap - 14) > 1) throw new Error(`${Math.round(gap)}px under the voices ${when}`);
  return at(row.querySelector(".voice-card")).height;
};
const STATES = [
  ["home", M, (d) => { if (!d.querySelector(".home-grid")) throw new Error("another page came up instead of Home"); }],
  ["home-mac", M + "?mac=1", null],
  ["onboarding-mac", M + "?mac=1", (d) => click(d, '[data-action="onboard-show"]')],
  ["home-empty", M + "?empty=1", null],
  ["home-first", M + "?first=1", null],
  ["onboarding", M + "?empty=1", (d) => click(d, '[data-action="onboard-show"]')],
  ["first-run-list", M + "?empty=1", async (d) => { click(d, '[data-action="onboard-show"]'); await sleep(300); click(d, '[data-action="first-run-next"]'); await sleep(300); }],
  ["first-run-list-mac", M + "?empty=1&mac=1", async (d) => { click(d, '[data-action="onboard-show"]'); await sleep(300); click(d, '[data-action="first-run-next"]'); await sleep(300); click(d, '[data-action="first-run-next"]'); await sleep(300); }],
  ["preflight", M, (d) => click(d, '[data-action="open-preflight"]')],
  ["preflight-open-blocks", M, async (d) => { click(d, '[data-action="open-preflight"]'); await sleep(300); d.querySelectorAll(".preflight-panel details, .preflight-panel summary").forEach((e) => { if (e.tagName === "DETAILS") e.open = true; }); }],
  ["live", M + "?live=1", null],
  ["live-drift", M + "?live=1&drift=1", null],
  ["live-allowed", M + "?live=1&allowed=1", null],
  // Eleven rules: the allowed one (youtube.com) is past the first six, which stay put; the line under them names it.
  ["live-many-allowed", M + "?live=1&many=1&allowed=1", (d) => { if (!/YouTube/.test(d.querySelector(".session-allowed")?.textContent ?? "")) throw new Error("allowed chip not named"); }],
  ["live-many-allowed-dark", M + "?live=1&many=1&allowed=1&dark=1", (d) => { if (!/YouTube/.test(d.querySelector(".session-allowed")?.textContent ?? "")) throw new Error("allowed chip not named"); }],
  ["live-all-allowed", M + "?live=1&many=1&allowed=all", (d) => { if (d.querySelectorAll(".session-rule-chips .rule-chip").length > 6) throw new Error("more than six distraction chips"); }],
  ["live-rules", M + "?live=1", (d) => click(d, '[data-action="open-session-rules"]')],
  ["settings", M + "?done=1", (d) => tab(d, "settings")],
  ["settings-rule-editor", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); [...d.querySelectorAll(".settings-rules-panel button")].find((b) => /add/i.test(b.textContent))?.click(); await sleep(300); const i = d.querySelector("#rule-name"); i.value = "Netflix"; i.dispatchEvent(new Event("input", { bubbles: true })); await sleep(300); d.querySelector('[data-rule-part="app"]').click(); }],
  ["settings-delete-all", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); [...d.querySelectorAll("button")].find((b) => /delete all history/i.test(b.textContent))?.click(); }],
  ["voice", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); }],
  ["voice-model-popup", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="open-model-info"]'); }],
  ["voice-memory-popup", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="open-memory-info"]'); }],
  ["voice-line-popup", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); [...d.querySelectorAll("button")].find((b) => /edit/i.test(b.textContent))?.click(); }],
  ["voice-tones-popup", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="new-tone"]'); }],
  ["voice-new-voice", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); [...d.querySelectorAll("button")].find((b) => /new voice/i.test(b.textContent))?.click(); }],
  ["voice-info", M + "?done=1&dad=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="voice-info"]'); }],
  ["voice-help", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="open-voice-help"]'); }],
  ["voice-delete", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="voice-info"][data-voice-id="profile:mum"]'); await sleep(400); click(d, '[data-action="confirm-delete-voice"]'); }],
  // Quit asks over the voice engine's download, which stays open under it.
  ["quit-over-download", M + "?live=1&done=1&nomodel=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="open-model-info"]'); await sleep(300); click(d, '[data-action="download-model-pack"]'); await sleep(1000); d.defaultView.__fire("quit-requested"); await sleep(300); if (!d.querySelector(".busy-panel")) throw new Error("no download popup"); const r = d.querySelector('[data-action="confirm-quit"]').getBoundingClientRect(); if (!d.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)?.closest('[data-action="confirm-quit"]')) throw new Error("the Quit question is not on top"); }],
  ["voice-lowram", M + "?done=1&lowram=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); }],
  ["voice-nomodel", M + "?done=1&nomodel=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); }],
  ["voice-offline", M, async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); }],
  // Opened in a wider window, which is then made narrower: in one go, and in small steps as a dragged edge does it. Looked at at once, and again with every other state's checks.
  ["voice-offline-narrowed", M, (d) => narrowVoice(d, 80)],
  ["voice-offline-dragged", M, (d) => narrowVoice(d, 10)],
  // The same on Settings: each card keeps as much room under its button as beside it.
  ["settings-narrowed", M + "?done=1", async (d) => { await narrow(d, 280, 10, async () => tab(d, "settings")); for (const b of d.querySelectorAll(".settings-feature-card .voice-summary > button")) { const room = b.closest(".settings-feature-card").getBoundingClientRect().bottom - b.getBoundingClientRect().bottom; if (room < 18) throw new Error(`${Math.round(room)}px left under "${b.textContent.trim()}" as the window gets narrower`); } }],
  ["webcam", M + "?done=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-webcam-settings"]'); }],
  ["history", M + "?big=1", (d) => tab(d, "history")],
  ["history-picker", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); click(d, '[data-action="toggle-week-picker"]'); }],
  ["history-apps", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); [...d.querySelectorAll('[data-action="history-pane"]')].pop()?.click(); }],
  ["history-many", M + "?many=1", (d) => tab(d, "history")],
  ["history-empty", M + "?empty=1", (d) => tab(d, "history")],
  ["report", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); click(d, ".history-item"); }],
  ["report-edit", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); click(d, ".history-item"); await sleep(500); click(d, '[data-action="edit-app"][data-kind="website"]'); await sleep(400); }],
  ["week-app-edit", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); [...d.querySelectorAll('[data-action="history-pane"]')].pop()?.click(); await sleep(400); click(d, '[data-action="edit-app"]'); await sleep(400); }],
  ["overlay-corner-more", M + "?view=overlay&live=1", (d) => click(d, '[data-action="toggle-overlay-more"]'), 228, 400],
  ["report-delete", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); click(d, ".history-item"); await sleep(500); click(d, '[data-action="ask-delete-session"]'); }],
  ["trends", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); click(d, '[data-action="open-trends"]'); }],
  ["share", M + "?big=1", async (d) => { tab(d, "history"); await sleep(600); click(d, '[data-action="open-share"]'); await sleep(900); }],
  ["overlay-corner", M + "?view=overlay&live=1", null, 228, 400],
  ["overlay-interrupt", M + "?view=overlay&live=1&drift=1", null, 420, 600],
  ["preflight-pomodoro", M, async (d) => { click(d, '[data-action="open-preflight"]'); await sleep(300); click(d, '[data-mode="pomodoro"]'); }],
  ["live-pomodoro-round", M + "?live=1&pomo=work", null],
  ["live-pomodoro-break", M + "?live=1&pomo=break", null],
  ["overlay-round-over", M + "?view=overlay&live=1&pomo=break&voice=1&speak_ms=60000", () => sleep(1500), 420, 600],
  ["overlay-break-over", M + "?view=overlay&live=1&pomo=break_over&voice=1&speak_ms=60000", () => sleep(1500), 420, 600],
  ["overlay-corner-break", M + "?view=overlay&live=1&pomo=break", (d) => click(d, '[data-action="dismiss-moment"]'), 228, 400],
  ["overlay-interrupt-voice", M + "?view=overlay&live=1&drift=1&voice=1&speak_ms=60000", () => sleep(1500), 420, 600],
  ["overlay-phone-voice", M + "?view=overlay&live=1&phone=1&voice=1&speak_ms=60000", () => sleep(1500), 420, 600],
  // Screens since the 2026-10-31 Mac pass. "dark=1" turns the app's dark theme on first.
  ["preflight-slider", M, async (d) => { click(d, '[data-action="open-preflight"]'); await sleep(300); const r = d.querySelector('.preflight-panel input[type="range"]'); r.value = r.max; r.dispatchEvent(new Event("input", { bubbles: true })); }],
  ["live-mac", M + "?live=1&mac=1", null],
  ["live-unreadable", M + "?live=1&unreadable=1", null],
  // The window made shorter with the page up: at 650px it just fits, and at 600 the scrollbar comes and narrows it. Looked at at once, since the next tick redraws the page.
  ["live-mac-shorter", M + "?live=1&mac=1", async (d) => { const w = d.defaultView, { style } = w.frameElement; for (const h of [1000, 650]) { style.height = `${h}px`; await sleep(300); } style.height = `${H}px`; await new Promise((r) => w.requestAnimationFrame(() => w.requestAnimationFrame(r))); if (d.querySelector(".session-side").getBoundingClientRect().bottom > d.querySelector(".active-session-controls").getBoundingClientRect().top) throw new Error("the cards run over the buttons as the window gets shorter"); }],
  ["live-dark", M + "?live=1&drift=1&dark=1", null],
  ["overlay-interrupt-voice-dark", M + "?view=overlay&live=1&drift=1&voice=1&speak_ms=60000&dark=1", () => sleep(1500), 420, 600],
  ["overlay-corner-dark", M + "?view=overlay&live=1&dark=1", null, 228, 400],
  ["settings-dark", M + "?done=1&dark=1", (d) => tab(d, "settings")],
  // Derek's hello widens his card and brings the row's scrollbar; five voices bring it from the start.
  ["voice-hello", M + "?done=1", async (d) => {
    // The mock has no real sound: nothing to decode, and playing it just starts.
    d.defaultView.OfflineAudioContext = undefined; d.defaultView.HTMLMediaElement.prototype.play = async () => {};
    tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800);
    const derek = d.querySelector(".voice-card:has(.voice-card-line)"), press = async (on) => { click(d, ".voice-card:has(.voice-card-line) .voice-play"); for (let i = 0; derek.classList.contains("is-speaking") !== on; i++) { if (i === 50) throw new Error("the hello doesn't follow its button"); await sleep(100); } await sleep(200); };
    const before = cardsHold(d, "with four voices");
    await press(true); cardsHold(d, "during a hello");
    await press(false); if (Math.abs(cardsHold(d, "after a hello") - before) > 1) throw new Error("the voice cards change height after a hello");
    await press(true);
  }],
  ["voice-five", M + "?done=1&dad=1", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); cardsHold(d, "with five voices"); }],
  ["first-run-voice-hello", M + "?empty=1&done=1", async (d) => { click(d, '[data-action="onboard-show"]'); await sleep(800); d.querySelector(".first-run-voices .voice-card:has(.voice-card-line)").classList.add("is-speaking"); }],
  // A recorded voice with its back to work lines only: the notice that it stays silent elsewhere.
  ["voice-gaps", M + "?done=1&tone=mom&clips=mom_see_from_here,mom_why_is_it_open,mom_come_over_there,mom_five_minutes_hour,mom_grounded,mom_counting_to_three", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="select-voice"][aria-label="Select Mum"]'); await sleep(800); if (!d.querySelector(".notice-voice-gap")) throw new Error("no voice gap notice"); }],
  ["preflight-gaps", M + "?done=1&tone=mom&clips=mom_see_from_here,mom_why_is_it_open,mom_come_over_there,mom_five_minutes_hour,mom_grounded,mom_counting_to_three", async (d) => { tab(d, "settings"); await sleep(300); click(d, '[data-action="open-voice-settings"]'); await sleep(800); click(d, '[data-action="select-voice"][aria-label="Select Mum"]'); await sleep(600); tab(d, "session"); await sleep(400); if (d.querySelector('[data-action="first-run-skip"]')) { click(d, '[data-action="first-run-skip"]'); await sleep(400); } click(d, '[data-action="open-preflight"]'); await sleep(600); if (!d.querySelector(".notice-voice-gap")) throw new Error("no voice gap notice on the start screen"); }],
  // Before the practice states: a practice left in storage ends the next session on load.
  // Its card needs a line that plays, and the mock's clips are not real files.
  ["session-over", M + "?live=1&done=1", async (d) => { d.defaultView.HTMLMediaElement.prototype.play = async () => {}; click(d, '[data-action="stop"]'); await sleep(1500); if (!d.querySelector(".session-over-card")) throw new Error("no Session done card"); }],
  // Getting started, every step through the practice.
  ["first-run-catch", M + "?empty=1", toPractice],
  ["first-run-practising", M + "?empty=1", async (d) => { await toPractice(d); click(d, '[data-action="first-run-practice"]'); await sleep(1000); }],
  ["first-run-practising-unreadable", M + "?empty=1&unreadable=1", async (d) => { await toPractice(d); click(d, '[data-action="first-run-practice"]'); await sleep(1000); if (!d.querySelector(".first-run-panel .notice-access")) throw new Error("no unreadable browser notice in the practice"); }],
  ["first-run-caught", M + "?empty=1", async (d) => { await toPractice(d); click(d, '[data-action="first-run-practice"]'); await sleep(8000); }],
];
// mock.html?dark=1 as the outer page runs every state in the dark theme.
const ALL_DARK = location.search.includes("dark=1");
const snap = window.webkit?.messageHandlers?.snap;
const results = [];
// mock.html#only=a,b lays out just those states.
const ONLY = new URLSearchParams(location.hash.slice(1)).get("only")?.split(",");
// The app opens the newest session's report at launch if none was offered yet. The page around the
// frames shares their storage, so whether the first frame showed Home or that report was a race.
localStorage.setItem("review.lastOffered", String(Number.MAX_SAFE_INTEGER));
for (const [name, url, setup, w, h] of STATES.filter(([n]) => !ONLY || ONLY.includes(n))) {
  if (ALL_DARK || url.includes("dark=1")) localStorage.setItem("supervisor-theme", "dark"); else localStorage.removeItem("supervisor-theme");
  const frame = document.createElement("iframe");
  frame.style.cssText = `position:fixed;left:0;top:0;width:${w || W}px;height:${h || H}px;border:0;z-index:9999;background:#fff`;
  document.body.appendChild(frame);
  const loaded = new Promise((r) => (frame.onload = r));
  frame.src = url;
  await loaded; await sleep(900);
  const d = frame.contentDocument;
  const s = d.createElement("style"); s.textContent = "*,*::before,*::after{animation:none!important;transition:none!important}"; d.head.appendChild(s);
  try {
    if (setup) await setup(d);
    await sleep(900);
    // The live bar fills once the session's report is in: wait for it, so no picture shows it empty.
    if (name.startsWith("live")) {
      for (let i = 0; !d.querySelector(".live-strip i"); i++) { if (i === 25) throw new Error("the live bar is empty"); await sleep(200); }
    }
    const sizes = {};
    for (const sel of [".app-shell", ".home-grid", ".modal-panel", ".preflight-panel", ".state-slab", ".interrupt-alert", ".settings-page", ".voice-page", ".webcam-page", ".history-page", ".report-slab", ".overlay-shell", ".cal-grid", ".quote-card", ".first-run-panel", ".history-item", ".voice-card", ".phrase-panel", ".trend-card"]) {
      // The tallest, since one card can lie over another.
      const r = [...d.querySelectorAll(sel)].map((el) => el.getBoundingClientRect()).sort((a, b) => b.height - a.height)[0]; if (r) sizes[sel] = [Math.round(r.width), Math.round(r.height)];
    }
    const w2 = frame.contentWindow;
    // Text cut off by its own box: wider than it can show, and not an intended ellipsis.
    const clipped = [];
    for (const el of d.querySelectorAll("button, .sofar-tiles *, .voice-card *, .interrupt-alert *, .share-card *, .report-slab *, .settings-page *, .preflight-panel *, .active-session-controls *")) {
      const cs = w2.getComputedStyle(el);
      if (!el.offsetParent || cs.textOverflow === "ellipsis" || !/hidden|clip/.test(cs.overflowX + cs.overflowY)) continue;
      if (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1) clipped.push(`${el.tagName.toLowerCase()}.${[...el.classList].join(".")} ${el.scrollWidth}x${el.scrollHeight} in ${el.clientWidth}x${el.clientHeight}`);
    }
    // Items of a centred row whose vertical centres differ: one sits higher than its neighbour.
    const misaligned = [];
    for (const row of d.querySelectorAll("body *")) {
      const cs = w2.getComputedStyle(row);
      if (!row.offsetParent || !/flex|grid/.test(cs.display) || cs.alignItems !== "center" || (/flex/.test(cs.display) && !cs.flexDirection.startsWith("row"))) continue;
      const items = [...row.children].filter((c) => { const k = w2.getComputedStyle(c); return c.offsetParent && !/absolute|fixed/.test(k.position) && k.alignSelf === "auto" && c.getBoundingClientRect().height > 0; })
        .map((c) => ({ c, r: c.getBoundingClientRect() }));
      for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
        const a = items[i].r, b = items[j].r;
        if (a.bottom <= b.top || b.bottom <= a.top) continue; // different lines of a wrapped row
        const mid = (r) => (r.top + r.bottom) / 2;
        if (Math.abs(mid(a) - mid(b)) > 1) misaligned.push(`${tag(row)}: ${tag(items[i].c)} and ${tag(items[j].c)} centres ${Math.abs(mid(a) - mid(b)).toFixed(1)}px apart`);
      }
    }
    // The session's buttons take their own clicks. Under a popup they aren't meant to.
    const covered = [];
    for (const b of d.querySelectorAll(".active-session-page button")) {
      b.scrollIntoView({ block: "center" });
      const r = b.getBoundingClientRect(), hit = d.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (!b.contains(hit) && !hit?.closest(".modal-backdrop, .feedback-toast")) covered.push(`${tag(b)} "${b.textContent.trim()}" under ${hit ? tag(hit) : "nothing"}`);
    }
    w2.scrollTo(0, 0);
    // A sticky Start button still in the window.
    const start = d.querySelector(".preflight-start");
    const startBottom = start ? Math.round(start.getBoundingClientRect().bottom) : null;
    if (snap) {
      // Every screenful of a page taller than the window, top to bottom.
      const theme = ALL_DARK || url.includes("dark=1") ? "dark" : "light";
      const vh = w2.innerHeight, pages = Math.min(6, Math.ceil(d.documentElement.scrollHeight / vh));
      for (let p = 0; p < pages; p++) {
        w2.scrollTo(0, p * vh); await sleep(150);
        await snap.postMessage({ name: `${name}${p ? `-p${p + 1}` : ""}-${W}x${H}-${theme}`, w: w || W, h: h || H });
      }
      w2.scrollTo(0, 0);
    }
    results.push({ name, viewport: [w2.innerWidth, w2.innerHeight], docH: d.documentElement.scrollHeight, hOverflow: d.documentElement.scrollWidth > w2.innerWidth, modals: d.querySelectorAll(".modal-panel").length, sizes, clipped, misaligned: [...new Set(misaligned)], overlaps: overlapsIn(d), covered, startBottom });
  } catch (e) { results.push({ name, error: String(e) }); }
  frame.remove();
}
return JSON.stringify(results);
