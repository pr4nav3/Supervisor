// Testing branch only. The same screen in both versions, in a 920x600 window; a sheet with the changed part side by side.
import { chromium } from "playwright";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const lines = JSON.parse(readFileSync(join(process.argv[2], "scripts/starter_lines.json"), "utf8")).phrases;
const mom = (...moments) => lines.filter((l) => l.tone === "mom" && moments.includes(l.moment ?? "nudge")).map((l) => l.id).join(",");
const sides = { before: 1421, after: 1422 };
mkdirSync("out/full", { recursive: true });
mkdirSync("out/part", { recursive: true });

const click = (page, sel) => page.evaluate((s) => { const el = document.querySelector(s); if (!el) throw new Error("missing " + s); el.click(); }, sel);
const wait = (page, ms) => page.waitForTimeout(ms);
const go = async (page, ...steps) => { for (const s of steps) { await click(page, s); await wait(page, 500); } };
const tab = (name) => `[data-tab="${name}"]`;
const act = (name) => `[data-action="${name}"]`;
const voicePage = (page, ...more) => go(page, tab("settings"), act("open-voice-settings"), ...more);
const sys = (extra) => `get_voice_backend_status: (a, base) => base().then((s) => ({ ...s, system: { ...s.system, ${extra} } }))`;
const flip = (...names) => async (page) => { for (const n of names) await click(page, `[data-stat-flip="${n}"]`); await wait(page, 600); };

// name, what it shows, mock query, overrides of the mock's answers, steps, the part for the sheet
const shots = [
  ["access-missing", "Getting started on a Mac, not allowed yet", "empty=1&mac=1", "", (p) => go(p, act("onboard-show")), ".first-run-panel"],
  ["access-allowed", "Getting started on a Mac, allowed", "empty=1&mac=1", `get_capture_access: () => ({ platform: "macos", permissions: { screen_recording: "granted", accessibility: "granted" }, accessibility_lost: false })`, (p) => go(p, act("onboard-show")), ".first-run-panel"],
  ["browser", "A browser that can't be read", "live=1&unreadable=1", "", null, ".notice-access"],
  ["engine-none", "Voice engine, not installed", "done=1&nomodel=1", "", (p) => voicePage(p, act("open-model-info")), ".voice-popup"],
  ["engine-none-small", "Voice engine, not installed, 4 GB computer", "done=1&nomodel=1", sys("total_ram_bytes: 4e9, available_ram_bytes: 2e9, has_enough_ram: false, too_small: true"), (p) => voicePage(p, act("open-model-info")), ".voice-popup"],
  ["engine", "Voice engine, installed", "done=1", "", (p) => voicePage(p, act("open-model-info")), ".voice-popup"],
  ["memory", "Memory, no line made yet", "done=1", "", (p) => voicePage(p, act("open-memory-info")), ".voice-popup"],
  ["memory-peak", "Memory, after lines were made", "done=1", sys("last_peak_ram_bytes: 3.1e9"), (p) => voicePage(p, act("open-memory-info")), ".voice-popup"],
  ["memory-unknown", "Memory that can't be read", "done=1", sys("available_ram_bytes: null, has_enough_ram: null"), (p) => voicePage(p, act("open-memory-info")), ".voice-popup"],
  ["memory-small", "Memory, 4 GB computer", "done=1", sys("total_ram_bytes: 4e9, available_ram_bytes: 2e9, has_enough_ram: false, too_small: true"), (p) => voicePage(p, act("open-memory-info")), ".voice-popup"],
  ["small-page", "Voice page, 4 GB computer", "done=1", sys("total_ram_bytes: 4e9, available_ram_bytes: 2e9, has_enough_ram: false, too_small: true"), (p) => voicePage(p), ".voice-grid"],
  ["help", "How voice cloning works", "done=1", "", (p) => voicePage(p, act("open-voice-help")), ".voice-popup"],
  ["checking", "Check for updates", "done=1", `get_voice_model_download: (a, base) => base().then((d) => (d.phase === "idle" ? d : { ...d, phase: "checking" }))`, (p) => voicePage(p, act("open-model-info"), act("download-model-pack")), ".busy-panel"],
  ["cancelling", "Canceling a download", "done=1&nomodel=1", `get_voice_model_download: (a, base) => base().then((d) => (d.phase === "idle" ? d : { ...d, phase: "cancelling", step: "downloading", downloaded_bytes: 7e8, total_bytes: 2.25e9 }))`, async (p) => { await voicePage(p, act("open-model-info"), act("download-model-pack")); await wait(p, 1500); }, ".busy-panel"],
  ["canceled", "After canceling, with finished parts", "done=1&nomodel=1", `get_voice_backend_status: (a, base) => base().then((s) => ({ ...s, model: { ...s.model, installed: false, installed_bytes: 8e8 }, runtime: { ...s.runtime, installed: true } })), get_voice_model_download: (a, base) => base().then((d) => ({ ...d, phase: window.__asked ? "idle" : "idle" }))`, async (p) => { await voicePage(p, act("open-model-info"), act("download-model-pack")); await p.waitForFunction(() => document.querySelector(".feedback-toast")?.textContent, null, { timeout: 5000 }); }, ".feedback-toast"],
  ["gap-phone", "A voice without Phone down lines", `done=1&tone=mom&clips=${mom("nudge", "roundover", "sessionover")}`, "", (p) => voicePage(p, `${act("select-voice")}[aria-label="Select Mum"]`), ".notice-voice-gap"],
  ["gap-all", "A voice with back to work lines only", `done=1&tone=mom&clips=${mom("nudge")}`, "", (p) => voicePage(p, `${act("select-voice")}[aria-label="Select Mum"]`), ".notice-voice-gap"],
  ["deleting-lines", "Deleting a voice's lines, keeping the voice", `done=1&tone=mom&clips=${mom("nudge")}`, `delete_voice_profile_clips: () => new Promise(() => {})`, (p) => voicePage(p, `${act("voice-info")}[data-voice-id="profile:mum"]`, act("confirm-delete-voice"), act("delete-voice-files")), ".busy-panel, .modal-panel"],
  ["report", "A session's report, two tiles turned over", "big=1", "", async (p) => { await go(p, tab("history")); await wait(p, 500); await go(p, ".history-item"); await flip("Focused", "Longest stretch")(p); }, ".report-stats"],
  ["week", "The week card, both tiles turned over", "big=1", `get_week_recap: (a, base) => base().then((r) => ({ ...r, recovery_median_seconds: null }))`, async (p) => { await go(p, tab("history")); await wait(p, 500); await flip("week:Longest stretch", "week:Recovery")(p); }, ".week-hero"],
  ["week-no-apps", "A week with nothing to list", "big=1", `get_week_recap: (a, base) => base().then((r) => ({ ...r, apps: [] }))`, async (p) => { await go(p, tab("history")); await wait(p, 500); await click(p, '[data-action="history-pane"][data-pane="apps"]'); await wait(p, 500); }, ".panel:has(> .empty)"],
  ["week-no-distractions", "A week without a distraction", "big=1", `get_week_recap: (a, base) => base().then((r) => ({ ...r, apps: r.apps.filter((x) => x.group !== "Distractions") }))`, async (p) => { await go(p, tab("history")); await wait(p, 500); await click(p, '[data-action="history-pane"][data-pane="apps"]'); await wait(p, 500); }, ".week-apps"],
  ["allowed", "An app that was allowed once", "big=1", `get_session_report: (a, base) => base().then((r) => { const app = r.apps.find((x) => x.group === "Work" && (x.kind === "website" || x.kind === "app") && !["untracked", "supervisor"].includes(x.key)); return { ...r, events: [...r.events, { at_offset_seconds: 5, kind: "allowed", detail: app.kind + ":" + app.key.toLowerCase() }] }; })`, async (p) => { await go(p, tab("history")); await wait(p, 500); await go(p, ".history-item", '[data-action="edit-app"][data-allowed="true"]'); }, ".app-edit-panel"],
  ["trends-locked", "Trends, one week in", "big=1&weeks=2", "", async (p) => { await go(p, tab("history")); await wait(p, 500); await go(p, act("open-trends")); }, ".trends-locked"],
  ["trends-recovery", "Trends without a return to work", "big=1", `get_trend_periods: (a, base) => base().then((all) => all.map((w) => ({ ...w, recovery_median_seconds: null })))`, async (p) => { await go(p, tab("history")); await wait(p, 500); await go(p, act("open-trends")); await p.evaluate(() => document.querySelector(".trend-recovery")?.scrollIntoView({ block: "center" })); await wait(p, 400); }, ".trend-recovery"],
  ["history-off", "History that can't be saved", "done=1", `get_session_snapshot: (a, base) => base().then((s) => ({ ...s, storage_notice: { kind: "off", reason: "the disk is full" } }))`, null, ".notice-storage"],
  ["damaged", "Saved lines that were damaged", "done=1", `get_phrase_library: () => Promise.reject("DAMAGED")`, null, "#last-error"],
];
const DAMAGED = { before: "Something Supervisor had saved couldn't be read. Try again.", after: "Something Supervisor had saved was damaged, so it was set aside. Try again." };

const browser = await chromium.launch();
const report = [];
for (const [name, title, query, over, steps, part] of shots) {
  const row = { name, title };
  for (const [side, port] of Object.entries(sides)) {
    const context = await browser.newContext({ viewport: { width: 920, height: 600 }, colorScheme: "light", deviceScaleFactor: 1.5, reducedMotion: "reduce" });
    const page = await context.newPage();
    page.on("pageerror", (e) => report.push(`${name} ${side} page error: ${e.message}`));
    await page.addInitScript(`{
      localStorage.setItem("review.lastOffered", "100000");
      const over = { ${over.replace("DAMAGED", DAMAGED[side])} };
      let held;
      Object.defineProperty(window, "__TAURI_INTERNALS__", { get: () => held, set: (v) => {
        const base = v.invoke;
        v.invoke = (cmd, args) => over[cmd] ? Promise.resolve(over[cmd](args, () => base(cmd, args))) : base(cmd, args);
        held = v;
      } });
    }`);
    try {
      await page.goto(`http://localhost:${port}/scripts/mac-ui-check/mock.html?${query}`);
      await page.waitForSelector(tab("settings"), { timeout: 30000 });
      await wait(page, 1200);
      if (steps) await steps(page);
      const el = page.locator(part).last();
      await el.scrollIntoViewIfNeeded({ timeout: 5000 });
      await wait(page, 300);
      const facts = await el.evaluate((node) => ({
        text: node.innerText.replace(/\s+/g, " ").slice(0, 700),
        wide: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        cut: [...node.querySelectorAll("*")].filter((x) => x.scrollWidth > x.clientWidth + 1 && x.clientWidth > 0 && getComputedStyle(x).overflowX !== "visible").map((x) => x.className || x.tagName),
        tall: [...node.querySelectorAll("[class*='-back'], [class*='-note'], p, span")].filter((x) => x.scrollHeight > x.clientHeight + 2 && x.clientHeight > 0 && getComputedStyle(x).display !== "inline").map((x) => x.className || x.tagName),
        box: node.getBoundingClientRect().toJSON(),
      }));
      await page.screenshot({ path: `out/full/${name}-${side}.png` });
      const b = facts.box, pad = 10;
      const x = Math.max(0, b.x - pad), y = Math.max(0, b.y - pad);
      await page.screenshot({ path: `out/part/${name}-${side}.png`, clip: { x, y, width: Math.min(920 - x, b.width + 2 * pad), height: Math.min(600 - y, b.height + 2 * pad) } });
      row[side] = facts;
    } catch (error) {
      report.push(`${name} ${side} FAILED: ${error.message.split("\n")[0]}`);
      await page.screenshot({ path: `out/full/${name}-${side}-failed.png` }).catch(() => {});
    }
    await context.close();
  }
  report.push(JSON.stringify(row));
}
writeFileSync("out/report.txt", report.join("\n"));
const img = (name, side) => { try { return `<img src="data:image/png;base64,${readFileSync(`out/part/${name}-${side}.png`).toString("base64")}">`; } catch { return "(no picture)"; } };
const sheet = (rows) => `<style>body{font:15px system-ui;margin:20px;width:1500px;background:#fff}h2{font-size:16px;margin:22px 0 6px}div{display:grid;grid-template-columns:1fr 1fr;gap:20px;align-items:start}img{max-width:100%;border:1px solid #bbb}b{grid-column:auto}</style><div><b>Before</b><b>After</b></div>${rows.map(([name, title]) => `<h2>${title}</h2><div><span>${img(name, "before")}</span><span>${img(name, "after")}</span></div>`).join("")}`;
const page = await browser.newPage({ viewport: { width: 1540, height: 900 } });
for (const [i, rows] of [shots.slice(0, 9), shots.slice(9, 18), shots.slice(18)].entries()) {
  await page.setContent(sheet(rows));
  await page.screenshot({ path: `out/sheet-${i + 1}.png`, fullPage: true });
}
await page.setContent(sheet(shots));
await page.screenshot({ path: "out/sheet.png", fullPage: true });
await browser.close();
console.log(report.join("\n"));
