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
  ["leftovers", "After a canceled download: the voice engine, parts of it on the disk", "done=1&nomodel=1", `get_voice_backend_status: (a, base) => base().then((s) => ({ ...s, model: { ...s.model, installed_bytes: 8e8, on_disk: true } }))`, (p) => voicePage(p, act("open-model-info")), ".voice-popup"],
  ["small", "4 GB computer: the voice engine, not installed", "done=1&nomodel=1", sys("total_ram_bytes: 4e9, available_ram_bytes: 2e9, has_enough_ram: false, too_small: true"), (p) => voicePage(p, act("open-model-info")), ".voice-popup"],
  ["small-installed", "4 GB computer: the voice engine, installed", "done=1", sys("total_ram_bytes: 4e9, available_ram_bytes: 2e9, has_enough_ram: false, too_small: true"), (p) => voicePage(p, act("open-model-info")), ".voice-popup"],
  ["history-off", "History that can't be saved", "done=1", `get_session_snapshot: (a, base) => base().then((s) => ({ ...s, storage_notice: { kind: "off", reason: "the disk is full" } }))`, null, ".notice-storage"],
  ["history-reset", "History that was damaged", "done=1", `get_session_snapshot: (a, base) => base().then((s) => ({ ...s, storage_notice: { kind: "reset", moved_to: "C:/Users/someone/AppData/Roaming/app.supervisor.desktop/supervisor.sqlite.damaged-1767280000", kept: true, sessions: "some" } }))`, null, ".notice-storage"],
  ["history-failed", "A save that failed", "done=1", `get_session_snapshot: (a, base) => base().then((s) => ({ ...s, storage_notice: { kind: "failed", reason: "the disk is full" } }))`, null, ".notice-storage"],
];
const DAMAGED = { before: "Something Supervisor had saved couldn't be read. Try again.", after: "Something Supervisor had saved was damaged, so it was set aside. Try again." };

const browser = await chromium.launch();
const report = [];
const HEIGHT = Number(process.argv[3]);
for (const [name, title, query, over, steps, part] of shots) {
  const row = { name, title };
  for (const [side, port] of Object.entries(sides)) {
    const context = await browser.newContext({ viewport: { width: 920, height: HEIGHT }, colorScheme: "light", deviceScaleFactor: 1.5, reducedMotion: "reduce" });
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
        buttons: [...node.querySelectorAll("button")].map((x) => `${x.innerText.trim()} ${Math.round(x.getBoundingClientRect().width)}x${Math.round(x.getBoundingClientRect().height)}${x.disabled ? " off" : ""}`),
        tall: [...node.querySelectorAll("[class*='-back'], [class*='-note'], p, span")].filter((x) => x.scrollHeight > x.clientHeight + 2 && x.clientHeight > 0 && getComputedStyle(x).display !== "inline").map((x) => x.className || x.tagName),
        box: node.getBoundingClientRect().toJSON(),
      }));
      await page.screenshot({ path: `out/full/${name}-${side}.png` });
      const b = facts.box, pad = 10;
      const x = Math.max(0, b.x - pad), y = Math.max(0, b.y - pad);
      await page.screenshot({ path: `out/part/${name}-${side}.png`, clip: { x, y, width: Math.min(920 - x, b.width + 2 * pad), height: Math.min(HEIGHT - y, b.height + 2 * pad) } });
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
await page.setContent(sheet(shots));
await page.screenshot({ path: "out/sheet.png", fullPage: true });
await browser.close();
console.log(report.join("\n"));
