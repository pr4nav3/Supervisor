// cdp.mjs eval "<js>" | evalfile <f> | shot <png> [w h]   (main page of the test copy, port 9377)
import fs from "node:fs";
const [cmd, a, b, c] = process.argv.slice(2);
const list = await (await fetch("http://127.0.0.1:9377/json")).json();
const view = process.env.VIEW ?? "";
const t = list.find((x) => x.type === "page" && (view ? x.url.includes(view) : !x.url.includes("view=")));
if (!t) { console.log("no page", list.map((x) => x.url)); process.exit(1); }
const ws = new WebSocket(t.webSocketDebuggerUrl); let id = 0; const wait = new Map();
const call = (method, params = {}) => new Promise((ok) => { wait.set(++id, ok); ws.send(JSON.stringify({ id, method, params })); });
ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id) { wait.get(d.id)?.(d); wait.delete(d.id); } };
await new Promise((ok) => (ws.onopen = ok));
if (cmd === "shot") {
  const r = await call("Page.captureScreenshot", { format: "png" });
  fs.writeFileSync(a, Buffer.from(r.result.data, "base64")); console.log("shot", a);
} else {
  const js = cmd === "evalfile" ? fs.readFileSync(a, "utf8") : a;
  const r = await call("Runtime.evaluate", { expression: `(async()=>{const inv=window.__TAURI_INTERNALS__.invoke;const sleep=(ms)=>new Promise(r=>setTimeout(r,ms));const q=(s)=>document.querySelector(s);const click=(s)=>{const e=q(s);if(!e)return 'missing '+s;if(e.disabled)return 'disabled '+s;e.click();return 'clicked '+s};${js}})()`, awaitPromise: true, returnByValue: true });
  const v = r.result?.exceptionDetails ? { error: r.result.exceptionDetails.exception?.description ?? r.result.exceptionDetails.exception?.value } : r.result?.result?.value;
  console.log(typeof v === "string" ? v : JSON.stringify(v, null, 1));
}
ws.close();
