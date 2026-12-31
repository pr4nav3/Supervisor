// Testing branch only: webkit-eval's job in Playwright's WebKit on Linux.
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
const { webkit } = createRequire(process.env.PW + "/")("playwright");
const [url, width, height, script] = process.argv.slice(2);
const browser = await webkit.launch();
const page = await browser.newPage({ viewport: { width: +width, height: +height } });
await page.exposeFunction("__snap", async ({ name, w, h }) => { await page.screenshot({ path: `${process.env.SNAP_DIR}/${name}.png`, clip: { x: 0, y: 0, width: w, height: h } }); return true; });
if (process.env.SNAP_DIR) await page.addInitScript(() => { if (window === top) Object.defineProperty(window, "webkit", { value: { messageHandlers: { snap: { postMessage: (b) => window.__snap(b) } } }, configurable: true }); });
await page.goto(url); await page.waitForTimeout(+(process.env.WAIT ?? 1200));
page.setDefaultTimeout(0);
console.log(await page.evaluate(`(async (STATE_WIDTH, STATE_HEIGHT) => { ${readFileSync(script, "utf8")}\n })(${+process.env.W || +width}, ${+process.env.H || +height})`));
await browser.close();
