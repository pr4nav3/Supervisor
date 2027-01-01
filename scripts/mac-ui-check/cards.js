// Testing branch only. The Voice page's row of cards, with and without its scrollbar, under several
// rules, each scored against what it should be: the row and the page 12px taller with the bar, the
// cards the same. RULES[name] = css, or [css, true] to put the cards in a box of their own.
const M = "http://127.0.0.1:1420/scripts/mac-ui-check/mock.html", sleep = (ms) => new Promise((r) => setTimeout(r, ms));
localStorage.setItem("review.lastOffered", String(Number.MAX_SAFE_INTEGER)); localStorage.removeItem("supervisor-theme");
const P = ".voice-roster-panel", L = `${P} .voice-list`, BLOCK = `${P}{display:block}${L}{margin-top:8px}`;
const ROWS = ".voice-grid{grid-auto-rows:max-content}", BOTH = ".voice-page,.voice-grid{grid-auto-rows:max-content}", COLUMN = ".voice-grid{display:flex;flex-direction:column;align-items:stretch}";
const INNER = ".voice-list{display:block}.inner{display:flex;align-items:stretch;gap:10px;width:max-content}";
const GRID = `${L}{display:grid;grid-auto-flow:column;grid-auto-columns:max-content;grid-auto-rows:max-content;justify-content:start}`;
const RULES = {
  "as it is": "",
  "both grids' rows": BOTH,
  "panel and row keep their own layout": `${P},${L}{contain:layout}`,
  "panel a block": BLOCK,
  "panel a block, rows": BLOCK + ROWS,
  "panel a block, both grids' rows": BLOCK + BOTH,
  "panel a flow-root, rows": BLOCK.replace("block", "flow-root") + ROWS,
  "inner a column": COLUMN,
  "panel a block, inner a column": BLOCK + COLUMN,
  "panel a block, both columns": BLOCK + COLUMN + ".voice-page{display:flex;flex-direction:column}",
  "row a grid, both grids' rows": GRID + BOTH,
  "row a grid, panel a block, both grids' rows": GRID + BLOCK + BOTH,
  "cards in a box": [INNER, true],
  "cards in a box, both grids' rows": [INNER + BOTH, true],
  "cards in a box, panel a block, both grids' rows": [INNER + BLOCK + BOTH, true],
  "cards in a box, panel a block, inner a column": [INNER + BLOCK + COLUMN, true],
};
const out = [], right = [];
let base;
for (const [rule, value] of Object.entries(RULES)) {
  const [css, wrap] = [value].flat(), said = [], off = [];
  const open = async (query, width = 920) => {
    const f = document.createElement("iframe");
    f.style.cssText = `position:fixed;left:0;top:0;width:${width}px;height:760px;border:0;z-index:9999;background:#fff`;
    document.body.appendChild(f);
    const loaded = new Promise((r) => (f.onload = r));
    f.src = M + query; await loaded; await sleep(700);
    const d = f.contentDocument, s = d.createElement("style");
    s.textContent = "*,*::before,*::after{animation:none!important;transition:none!important}" + css; d.head.appendChild(s);
    d.querySelector('[data-tab="settings"]').click(); await sleep(300); d.querySelector('[data-action="open-voice-settings"]').click(); await sleep(700);
    if (wrap) { const row = d.querySelector(L), box = d.createElement("div"); box.className = "inner"; box.append(...row.children); row.append(box); await sleep(300); }
    return f;
  };
  const look = (f, name, bar) => {
    const d = f.contentDocument, row = d.querySelector(L), at = (el) => el.getBoundingClientRect(), card = row.querySelector(".voice-card");
    const now = { row: at(row).height, card: at(card).height, gap: at(d.querySelector(".voice-tiles")).top - at(d.querySelector(P)).bottom, tail: d.documentElement.scrollHeight - at(d.querySelector(".clips-foot")).bottom - d.defaultView.scrollY, page: d.documentElement.scrollHeight };
    const past = Math.max(...[...row.querySelectorAll(".voice-card-foot")].map((e) => at(e).bottom - (at(e.closest(".voice-card")).bottom - 12)));
    base ??= { ...now };
    const has = row.offsetHeight - row.clientHeight > 4, want = { row: base.row + (bar ? 12 : 0), card: base.card, gap: base.gap, tail: base.tail };
    if (f.offsetWidth === 920) want.page = base.page + (bar ? 12 : 0);
    const bad = Object.keys(want).filter((k) => Math.abs(want[k] - now[k]) > 1).map((k) => `${k} ${now[k].toFixed(0)} not ${want[k].toFixed(0)}`);
    if (has !== bar) bad.push(has ? "a bar" : "no bar");
    if (past > 0.5) bad.push(`buttons ${past.toFixed(0)}px too low`);
    if (bad.length) off.push(name);
    said.push(`${name}: ${bad.length ? bad.join(", ") : "right"}`);
  };
  const size = async (f, to) => { let x = f.offsetWidth; while (x !== to) { x += Math.sign(to - x) * Math.min(10, Math.abs(to - x)); f.style.width = `${x}px`; await sleep(16); } await sleep(300); };
  const fresh = async (f) => { const b = f.contentDocument.body; b.style.display = "none"; b.offsetHeight; b.style.display = ""; await sleep(60); };
  try {
    let f = await open("?done=1"); look(f, "four", false);
    const derek = f.contentDocument.querySelector(".voice-card:has(.voice-card-line)");
    for (const turn of ["hello", "second hello"]) {
      derek.classList.add("is-speaking"); await sleep(200); look(f, turn, true);
      derek.classList.remove("is-speaking"); await sleep(200); look(f, `${turn} over`, false);
    }
    f.remove();
    f = await open("?done=1&dad=1"); look(f, "five", true); await fresh(f); look(f, "five afresh", true);
    await size(f, 1200); look(f, "widened", false); await size(f, 920); look(f, "and back", true); f.remove();
    f = await open("?done=1&dad=1", 1200); look(f, "five opened wide", false); await size(f, 920); look(f, "narrowed", true); f.remove();
  } catch (e) { off.push("error"); said.push(String(e)); }
  if (!off.length) right.push([rule, css, Boolean(wrap)]);
  out.push(`CARDS ${off.length ? `${off.length} wrong` : "ALL RIGHT"} | ${rule} | ${said.filter((t) => !t.endsWith(": right")).join(" | ")}`);
}
// The same row in Getting started, where it stands in a popup.
for (const [rule, css] of [["as it is", ""], ["popup's rows", ".first-run-panel{grid-auto-rows:max-content}"]]) {
  const f = document.createElement("iframe");
  f.style.cssText = "position:fixed;left:0;top:0;width:920px;height:760px;border:0;z-index:9999;background:#fff"; document.body.appendChild(f);
  const loaded = new Promise((r) => (f.onload = r)); f.src = `${M}?empty=1&done=1&dad=1`; await loaded; await sleep(700);
  const d = f.contentDocument, s = d.createElement("style"); s.textContent = css; d.head.appendChild(s);
  d.querySelector('[data-action="onboard-show"]').click(); await sleep(800);
  const row = d.querySelector(".first-run-voices"), b = (e) => e.getBoundingClientRect().bottom;
  out.push(`FIRST RUN ${rule}: ${row.children.length} cards, row ${row.offsetHeight}${row.offsetHeight - row.clientHeight > 4 ? " with a bar" : ""}, buttons ${Math.max(...[...row.querySelectorAll(".voice-card-foot")].map((e) => b(e) - b(e.closest(".voice-card")) + 12)).toFixed(0)}px too low`);
  f.remove();
}
out.push(`WINNER ${JSON.stringify(right.find(([rule, , wrap]) => !wrap && rule !== "as it is") ?? null)}`);
return JSON.stringify(out);
