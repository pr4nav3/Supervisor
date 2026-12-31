// Testing branch only. Every state opened at one size and resized to another, against the same
// state opened at that size: boxes, the layout check's own rules, and pictures.
// #part=1/3 takes a third of the states; #plant=... puts a known fault on the Voice page.
const text = await (await fetch("/scripts/mac-ui-check/states.js")).text();
const cut = (a, b) => text.slice(text.indexOf(a), text.indexOf(b, text.indexOf(a)));
const { STATES, sleep, tag, overlapsIn } = new Function(`${cut("const W =", "// mock.html?dark=1 as")}; return { STATES, sleep, tag, overlapsIn };`)();
const rules = new Function("d", "frame", "overlapsIn", "tag", `${cut("    const sizes = {};", "    if (snap) {")}; return { sizes, clipped, misaligned: [...new Set(misaligned)], overlaps: overlapsIn(d), covered, startBottom };`);
const snap = window.webkit?.messageHandlers?.snap;
const hash = new URLSearchParams(location.hash.slice(1)), only = hash.get("only")?.split(","), plant = hash.get("plant");
const [part, parts] = (hash.get("part") ?? "1/1").split("/").map(Number);
localStorage.setItem("review.lastOffered", String(Number.MAX_SAFE_INTEGER));
const all = STATES.filter(([n, , , w]) => !w && !/shorter|narrowed|dragged/.test(n) && (!only || only.includes(n)));
const mine = all.slice(Math.floor(((part - 1) * all.length) / parts), Math.floor((part * all.length) / parts));
const NORMAL = [920, 760], WIDE = [1200, 760], LOW = [920, 600], FULL = [1512, 944];
// From, to, and whether the edge is dragged or full screen jumps.
const WAYS = [["narrower", WIDE, NORMAL, 10], ["wider", NORMAL, WIDE, 10], ["shorter", NORMAL, LOW, 10], ["taller", LOW, NORMAL, 10], ["leave-full-screen", FULL, NORMAL, 0], ["to-full-screen", NORMAL, FULL, 0]];
const out = [], notes = [];
let same = 0;

const boxes = (d) => {
  const found = new Map(), w = d.defaultView;
  const walk = (el, path) => {
    const r = el.getBoundingClientRect();
    const words = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.data.trim()).join(" ");
    found.set(path, { name: tag(el), at: [r.left, r.top + w.scrollY, r.width, r.height], words, font: w.getComputedStyle(el).fontSize });
    if (el.tagName !== "svg") [...el.children].forEach((c, i) => walk(c, `${path}/${i}`));
  };
  walk(d.body, "");
  return found;
};
const differ = (was, now) => {
  const off = [], words = [];
  for (const [path, a] of was) {
    const b = now.get(path);
    if (!b) { off.push([1e6, `${a.name} is gone`]); continue; }
    if (a.name !== b.name) { off.push([1e6, `${a.name} is ${b.name}`]); continue; }
    if (a.words !== b.words) words.push(`"${a.words}" / "${b.words}"`);
    const by = a.at.map((n, i) => b.at[i] - n), most = Math.max(...by.map(Math.abs));
    // Its own size first; a move alone is mostly a neighbour's doing.
    if (!a.at[2] && !a.at[3] && !b.at[2] && !b.at[3]) continue;
    if (most > 1 || a.font !== b.font) off.push([Math.max(Math.abs(by[2]), Math.abs(by[3])) * 1000 + most, `${a.name} ${a.at.map((n) => n.toFixed(0)).join(",")} now ${b.at.map((n) => n.toFixed(0)).join(",")}${a.font !== b.font ? ` font ${a.font} now ${b.font}` : ""}`]);
  }
  for (const [path, b] of now) if (!was.has(path)) off.push([1e6, `${b.name} is new`]);
  off.sort((x, y) => y[0] - x[0]);
  return { count: off.length, list: off.slice(0, 5).map(([, t]) => t), words: words.slice(0, 3) };
};
const problems = (name, f) => {
  const d = f.contentDocument, w = f.contentWindow, r = rules(d, f, overlapsIn, tag), p = [];
  if (d.documentElement.scrollWidth > w.innerWidth) p.push("horizontal overflow");
  if (r.sizes[".modal-panel"]?.[1] > w.innerHeight) p.push("popup taller than the window");
  if (/^(home|live)/.test(name) && !/^live-(mac|unreadable)$/.test(name) && d.documentElement.scrollHeight > w.innerHeight) p.push(`page scrolls ${d.documentElement.scrollHeight}`);
  if (r.startBottom > w.innerHeight) p.push("Start below the window");
  p.push(...r.clipped.map((t) => `cut off: ${t}`), ...r.misaligned.map((t) => `out of line: ${t}`), ...r.overlaps.map((t) => `overlap: ${t}`), ...r.covered.map((t) => `covered: ${t}`));
  w.scrollTo(0, 0);
  return p;
};
const picture = async (f, name) => {
  if (!snap) return;
  const w = f.contentWindow, vh = w.innerHeight, pages = Math.min(6, Math.ceil(f.contentDocument.documentElement.scrollHeight / vh));
  f.contentDocument.activeElement?.blur();
  f.style.zIndex = 99999;
  for (let p = 0; p < pages; p++) { w.scrollTo(0, p * vh); await sleep(100); await snap.postMessage({ name: `${name}-p${p + 1}`, w: w.innerWidth, h: vh }); }
  w.scrollTo(0, 0); f.style.zIndex = 9999;
};

for (const [name, url, setup] of mine) {
  if (url.includes("dark=1")) localStorage.setItem("supervisor-theme", "dark"); else localStorage.removeItem("supervisor-theme");
  const frames = await Promise.all(WAYS.map(async ([way, from]) => {
    const f = document.createElement("iframe");
    f.style.cssText = `position:fixed;left:0;top:0;width:${from[0]}px;height:${from[1]}px;border:0;z-index:9999;background:#fff`;
    document.body.appendChild(f);
    const loaded = new Promise((r) => (f.onload = r));
    f.src = url; await loaded; await sleep(900);
    const d = f.contentDocument, s = d.createElement("style");
    s.textContent = "*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}*:focus,*:focus-visible{outline-color:transparent!important}" + (plant === "old-rows" ? ".moment-grid{grid-auto-rows:auto!important}" : "");
    d.head.appendChild(s);
    try {
      if (setup) await setup(d);
      await sleep(900);
      for (let i = 0; name.startsWith("live") && !d.querySelector(".live-strip i"); i++) { if (i === 25) throw new Error("the live bar is empty"); await sleep(200); }
      if (plant === "frozen") { const g = d.querySelector(".moment-grid"); g.style.height = `${g.offsetHeight}px`; }
    } catch (e) { f.failed = String(e); }
    return f;
  }));
  const failed = frames.find((f) => f.failed);
  if (failed) { notes.push(`${name}: could not be opened: ${failed.failed}`); frames.forEach((f) => f.remove()); continue; }
  // The four sizes as they are when opened there.
  const opened = {};
  for (const [i, [, from]] of WAYS.entries()) {
    const key = from.join("x");
    if (opened[key]) continue;
    opened[key] = { boxes: boxes(frames[i].contentDocument), problems: problems(name, frames[i]) };
    if (key !== "920x760" && key !== "920x600" && opened[key].problems.length) notes.push(`${name} opened at ${key}: ${opened[key].problems.slice(0, 4).join("; ")}`);
    await picture(frames[i], `${name}__${key}__opened`);
  }
  for (const [i, [way, from, to, step]] of WAYS.entries()) {
    const f = frames[i], d = f.contentDocument, w = f.contentWindow, key = to.join("x"), ref = opened[key];
    const frame = () => new Promise((r) => w.requestAnimationFrame(r));
    let [x, y] = from;
    const by = (a, b) => (step ? a + Math.sign(b - a) * Math.min(step, Math.abs(b - a)) : b);
    while (x !== to[0] || y !== to[1]) { x = by(x, to[0]); y = by(y, to[1]); f.style.width = `${x}px`; f.style.height = `${y}px`; await frame(); }
    await frame();
    const once = overlapsIn(d).filter((t) => !ref.problems.includes(`overlap: ${t}`)), first = differ(ref.boxes, boxes(d));
    await sleep(700); w.scrollTo(0, 0);
    const kept = boxes(d), later = differ(ref.boxes, kept), wrong = problems(name, f).filter((t) => !ref.problems.includes(t));
    await picture(f, `${name}__${key}__${way}`);
    const seen = boxes(d);
    d.body.style.display = "none"; d.body.offsetHeight; d.body.style.display = ""; await sleep(60); w.scrollTo(0, 0);
    const again = boxes(d), fresh = differ(ref.boxes, again), stale = differ(again, kept), shown = differ(again, seen);
    if (!once.length && !wrong.length && !later.count && !first.count && !stale.count) { same++; continue; }
    out.push(`${name}, ${way}: ${wrong.length ? `WRONG ${wrong.join("; ")} | ` : ""}${once.length ? `AT ONCE ${once.join("; ")} | ` : ""}${first.count} off at once, ${later.count} after 0.7 s, ${fresh.count} laid out afresh | STALE ${stale.count}, in the picture ${shown.count}${stale.count ? ": " + stale.list.join("; ") : ""} | ${(later.count ? later : first).list.join("; ")}${later.words.length ? ` | words ${later.words.join(", ")}` : ""}`);
  }
  frames.forEach((f) => f.remove());
}
return JSON.stringify([`PART ${part}/${parts}${plant ? ` with a planted fault (${plant})` : ""}: ${mine.length} states, ${same} resizes the same as opened there, ${out.length} not`, ...out.map((t) => `OFF ${t}`), ...notes.map((t) => `NOTE ${t}`)]);
