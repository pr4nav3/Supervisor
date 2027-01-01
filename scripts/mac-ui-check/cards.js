// Testing branch only. The Voice page's row of cards, with and without its scrollbar, under
// several rules: how tall the row and its cards are, and how far a card's buttons run past it.
const M = "http://127.0.0.1:1420/scripts/mac-ui-check/mock.html", sleep = (ms) => new Promise((r) => setTimeout(r, ms));
localStorage.setItem("review.lastOffered", String(Number.MAX_SAFE_INTEGER)); localStorage.removeItem("supervisor-theme");
const RULES = {
  "as it is": "",
  "panel a grid": ".voice-roster-panel{display:grid;grid-template-columns:minmax(0,1fr)}",
  "panel a grid, max-content rows": ".voice-roster-panel{display:grid;grid-template-columns:minmax(0,1fr);grid-auto-rows:max-content}",
  "panel a block": ".voice-roster-panel{display:block}.voice-list{margin-top:8px}",
  "row flex none": ".voice-list{flex:none}",
  "row min-height max-content": ".voice-list{min-height:max-content}",
  "row height max-content": ".voice-list{height:max-content}",
  "row a grid": ".voice-list{display:grid;grid-auto-flow:column;grid-auto-columns:max-content;grid-auto-rows:max-content;justify-content:start}",
  "page rows max-content": ".voice-grid{grid-auto-rows:max-content}",
  "page a flex column": ".voice-page,.voice-grid{display:flex;flex-direction:column}",
  "cards min-height": ".voice-card{min-height:max-content}",
  "always a scrollbar": ".voice-list{overflow-x:scroll}",
};
const out = [];
for (const [rule, css] of Object.entries(RULES)) {
  const said = [];
  const open = async (query, width = 920) => {
    const f = document.createElement("iframe");
    f.style.cssText = `position:fixed;left:0;top:0;width:${width}px;height:760px;border:0;z-index:9999;background:#fff`;
    document.body.appendChild(f);
    const loaded = new Promise((r) => (f.onload = r));
    f.src = M + query; await loaded; await sleep(700);
    const d = f.contentDocument, s = d.createElement("style");
    s.textContent = "*,*::before,*::after{animation:none!important;transition:none!important}" + css; d.head.appendChild(s);
    d.querySelector('[data-tab="settings"]').click(); await sleep(300); d.querySelector('[data-action="open-voice-settings"]').click(); await sleep(700);
    return f;
  };
  const look = (f, name) => {
    const d = f.contentDocument, row = d.querySelector(".voice-list"), h = (el) => el.getBoundingClientRect().height.toFixed(0);
    const past = Math.max(...[...row.querySelectorAll(".voice-card-foot")].map((e) => e.getBoundingClientRect().bottom - (e.closest(".voice-card").getBoundingClientRect().bottom - 12)));
    said.push(`${name}: row ${h(row)}${row.offsetHeight - row.clientHeight > 4 ? " with a bar" : ""}, cards ${h(row.children[1])}, buttons ${past > 0.5 ? `${past.toFixed(0)}px TOO LOW` : "in"}, page ${d.documentElement.scrollHeight}`);
  };
  const size = async (f, to) => { let x = f.offsetWidth; while (x !== to) { x += Math.sign(to - x) * Math.min(10, Math.abs(to - x)); f.style.width = `${x}px`; await sleep(16); } await sleep(300); };
  const fresh = async (f) => { const b = f.contentDocument.body; b.style.display = "none"; b.offsetHeight; b.style.display = ""; await sleep(60); };
  try {
    let f = await open("?done=1"); look(f, "4 voices");
    const derek = f.contentDocument.querySelector(".voice-card:has(.voice-card-line)");
    derek.classList.add("is-speaking"); await sleep(300); look(f, "says hello");
    derek.classList.remove("is-speaking"); await sleep(300); look(f, "hello over"); f.remove();
    f = await open("?done=1&dad=1"); look(f, "5 voices"); await fresh(f); look(f, "afresh");
    await size(f, 1200); look(f, "widened"); await size(f, 920); look(f, "and back"); f.remove();
    f = await open("?done=1&dad=1", 1200); look(f, "5 opened wide"); await size(f, 920); look(f, "narrowed"); f.remove();
  } catch (e) { said.push(String(e)); }
  out.push(`CARDS ${rule} | ${said.join(" | ")}`);
}
return JSON.stringify(out);
