// Pictures only, never for main: every place that speaks of missing Accessibility, on whatever
// src/ is checked out, with how tall each page is.  node scripts/wording/shoot.mjs before|after
import { webkit } from "playwright";
import { mkdirSync } from "node:fs";
const when = process.argv[2];
mkdirSync("pictures", { recursive: true });
const browser = await webkit.launch();
const MOCK = "http://127.0.0.1:1420/scripts/mac-ui-check/mock.html";
const start = async (page) => { await page.click('[data-action="open-preflight"]'); await page.waitForSelector(".notice-access"); };
const places = {
  timer: { url: "?view=overlay&live=1&mac=1&unseen=1", size: [228, 260], ready: ".overlay-slab h2" },
  "timer-more": { url: "?view=overlay&live=1&mac=1&unseen=1", size: [228, 400], ready: ".overlay-slab h2", act: (page) => page.click('[data-action="toggle-overlay-more"]') },
  session: { url: "?live=1&mac=1&unseen=1", size: [920, 600], ready: ".notice-access" },
  "session-lost": { url: "?live=1&mac=1&unseen=1&lost=1", size: [920, 600], ready: ".notice-access" },
  start: { url: "?mac=1", size: [920, 600], ready: '[data-action="open-preflight"]', act: start },
  "start-lost": { url: "?mac=1&lost=1", size: [920, 600], ready: '[data-action="open-preflight"]', act: start },
};
for (const theme of ["light", "dark"]) {
  for (const [name, { url, size: [width, height], ready, act }] of Object.entries(places)) {
    const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 2 });
    page.on("dialog", (dialog) => dialog.dismiss());
    await page.addInitScript((dark) => { if (dark) localStorage.setItem("supervisor-theme", "dark"); else localStorage.removeItem("supervisor-theme"); localStorage.setItem("review.lastOffered", String(Number.MAX_SAFE_INTEGER)); }, theme === "dark");
    await page.goto(MOCK + url + (theme === "dark" ? "&dark=1" : ""));
    await page.waitForSelector(ready);
    await act?.(page);
    await page.waitForTimeout(900);
    const facts = await page.evaluate(() => {
      const tall = (sel) => { const el = document.querySelector(sel); return el && Math.ceil(el.getBoundingClientRect().height); };
      const lines = (el) => el && new Set([...(() => { const r = document.createRange(); r.selectNodeContents(el); return r.getClientRects(); })()].map((box) => Math.round(box.top))).size;
      return { heading: document.querySelector(".overlay-slab h2, .active-state-card h2")?.textContent, under: document.querySelector(".overlay-slab p")?.textContent, notice: document.querySelector(".notice-access span")?.textContent,
        notice_lines: lines(document.querySelector(".notice-access span")), notice_tall: tall(".notice-access"), timer_tall: tall(".overlay-shell"), page_tall: document.documentElement.scrollHeight,
        panel_scrolls: (() => { const el = document.querySelector(".preflight-panel"); return el && [el.scrollHeight, el.clientHeight]; })(), sideways: document.documentElement.scrollWidth - innerWidth };
    });
    console.log(when, theme, name, JSON.stringify(facts));
    await page.screenshot({ path: `pictures/${name}-${theme}-${when}.png` });
    if (name.startsWith("session")) await page.screenshot({ path: `pictures/${name}-${theme}-${when}-whole.png`, fullPage: true });
    await page.close();
  }
}
await browser.close();
