// Test only, never for main: real presses on the reminder card's button in WebKit and Chromium,
// with the page redrawn between the press and the release, on whatever src/ is checked out.
//   node scripts/click-proof/proof.mjs lost|kept
import { chromium, webkit } from "playwright";

const want = process.argv[2];
const MOCK = "http://127.0.0.1:1420/scripts/mac-ui-check/mock.html";
let wrong = 0;

async function tried(engine, name, { url, action, change, hold = 80, key }) {
  const browser = await engine.launch();
  const page = await browser.newPage({ viewport: { width: 420, height: 420 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  await page.goto(MOCK + url);
  const button = page.locator(`[data-action="${action}"]`).first();
  await button.waitFor();
  await page.waitForTimeout(6000); // past the card's own first redraws and its spoken line
  await page.evaluate(() => {
    const inner = window.__TAURI_INTERNALS__;
    const invoke = inner.invoke;
    window.__change = {};
    inner.invoke = async (command, args) => {
      const reply = await invoke(command, args);
      if (command === "get_session_snapshot" && reply.current) {
        const next = structuredClone(reply);
        Object.assign(next.current, window.__change.current);
        if (next.current.focus) Object.assign(next.current.focus, window.__change.focus);
        return next;
      }
      return reply;
    };
    window.__got = [];
    for (const kind of ["mousedown", "mouseup", "keydown", "keyup", "click"]) document.addEventListener(kind, () => window.__got.push(kind), true);
  });
  // The reading a reminder comes with, and time for what it draws.
  await page.evaluate(async () => { window.__change = { focus: { should_nudge: true } }; window.__fire("session-nudge"); });
  await page.waitForTimeout(1500);
  const at = await button.boundingBox();
  await page.evaluate((action) => {
    window.__pressed = document.querySelector(`[data-action="${action}"]`);
    window.__got = [];
  }, action);
  if (key) {
    await button.focus();
    await page.keyboard.down("Space");
  } else {
    await page.mouse.move(at.x + at.width / 2, at.y + at.height / 2);
    await page.mouse.down();
  }
  await page.evaluate((change) => { window.__change = change; window.__fire("session-nudge"); }, change);
  await page.waitForTimeout(hold);
  const replaced = await page.evaluate(() => !window.__pressed.isConnected);
  if (key) await page.keyboard.up("Space"); else await page.mouse.up();
  await page.waitForTimeout(300);
  const got = await page.evaluate(() => window.__got);
  const clicked = got.includes("click");
  const fine = want === "lost" ? replaced && !clicked : !replaced && clicked;
  if (!fine) wrong += 1;
  console.log(`${fine ? "as expected" : "NOT AS EXPECTED"}  ${engine.name()}  ${name}: button replaced while held ${replaced}, events ${got.join(" ")}${errors.length ? `, page errors ${errors}` : ""}`);
  await browser.close();
}

/** Pressed, let go away from the button or never: the page has to be drawn again all the same. */
async function goesOn(engine, name, letGo, wait) {
  const browser = await engine.launch();
  const page = await browser.newPage({ viewport: { width: 420, height: 420 } });
  await page.goto(MOCK + "?view=overlay&live=1&drift=1");
  const button = page.locator('[data-action="dismiss-distraction"]').first();
  await button.waitFor();
  await page.waitForTimeout(2500);
  await page.evaluate(() => { window.__pressed = document.querySelector('[data-action="dismiss-distraction"]'); });
  const at = await button.boundingBox();
  await page.mouse.move(at.x + at.width / 2, at.y + at.height / 2);
  await page.mouse.down();
  await page.evaluate(async () => { await window.__TAURI_INTERNALS__.invoke("set_session_exception", { allowed: true }); window.__fire("session-nudge"); });
  await letGo(page);
  await page.waitForTimeout(wait);
  const redrawn = await page.evaluate(() => !window.__pressed.isConnected);
  if (!redrawn) wrong += 1;
  console.log(`${redrawn ? "as expected" : "NOT AS EXPECTED"}  ${engine.name()}  ${name}: drawn again ${redrawn}`);
  await browser.close();
}

const CARD = "?view=overlay&live=1&drift=1";
for (const engine of [webkit, chromium]) {
  // On the fixed page this reading must not redraw at all, so only the first column differs.
  await tried(engine, "the reading after a reminder, Back to my task", { url: CARD, action: "dismiss-distraction", change: { focus: { should_nudge: false } } });
  await tried(engine, "the reading after a reminder, Allow once", { url: CARD, action: "allow-session", change: { focus: { should_nudge: false } } });
  await tried(engine, "another reminder counted, Back to my task", { url: CARD, action: "dismiss-distraction", change: { focus: { should_nudge: true }, current: { metrics: { focused_seconds: 9, nudges: 7 } } } });
  await tried(engine, "the same with the space bar", { url: CARD, action: "dismiss-distraction", key: true, change: { focus: { should_nudge: true }, current: { metrics: { focused_seconds: 9, nudges: 7 } } } });
  if (want === "kept") {
    await goesOn(engine, "let go beside the button", async (page) => { await page.mouse.move(5, 5); await page.mouse.up(); }, 300);
    await goesOn(engine, "let go outside the window", async (page) => { await page.mouse.move(-50, -50); await page.mouse.up(); }, 5600);
    await goesOn(engine, "never let go", async () => {}, 5600);
  }
}
process.exit(wrong ? 1 : 0);
