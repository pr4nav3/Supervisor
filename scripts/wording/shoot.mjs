// Pictures only: what the timer could say over a website on a Mac without Accessibility.
import { webkit } from "playwright";
import { mkdirSync } from "node:fs";
mkdirSync("pictures", { recursive: true });
const browser = await webkit.launch();
const page = await browser.newPage({ viewport: { width: 228, height: 260 }, deviceScaleFactor: 2 });
page.on("dialog", (dialog) => dialog.dismiss());
const wordings = {
  "0-now": () => {
    const slab = document.querySelector(".overlay-slab");
    slab.className = "state-slab overlay-slab state-focused";
    slab.querySelector("h2").textContent = "On task";
  },
  "A-tag": () => {
    const slab = document.querySelector(".overlay-slab");
    slab.className = "state-slab overlay-slab state-focused";
    slab.querySelector("h2").textContent = "On task";
    slab.insertAdjacentHTML("afterbegin", `<span class="overlay-muted-tag">Can't see sites</span>`);
  },
  "B-heading": () => {
    const slab = document.querySelector(".overlay-slab");
    slab.className = "state-slab overlay-slab state-suspicious";
    slab.querySelector("h2").textContent = "Can't see site";
    slab.querySelector("p").textContent = "Allow Accessibility.";
  },
};
for (const theme of ["light", "dark"]) {
  for (const [name, change] of Object.entries(wordings)) {
    await page.goto(`http://127.0.0.1:1420/scripts/mac-ui-check/mock.html?view=overlay&live=1${theme === "dark" ? "&dark=1" : ""}`);
    await page.waitForSelector(".overlay-slab h2");
    await page.evaluate((dark) => { if (dark) { localStorage.setItem("supervisor-theme", "dark"); } else { localStorage.removeItem("supervisor-theme"); } }, theme === "dark");
    await page.reload();
    await page.waitForSelector(".overlay-slab h2");
    await page.waitForTimeout(700);
    await page.evaluate(change);
    const facts = await page.evaluate(() => ({ heading: document.querySelector(".overlay-slab h2").textContent, needs: Math.ceil(document.querySelector(".overlay-shell").getBoundingClientRect().height), wide: document.documentElement.scrollWidth }));
    console.log(theme, name, JSON.stringify(facts));
    await page.screenshot({ path: `pictures/${theme}-${name}.png` });
  }
}
await browser.close();
