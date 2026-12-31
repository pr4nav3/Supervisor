/* The live site's script. Edited by hand; notes/plans/landing-mockups is history, not the source. */
(function () {
  var reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  /* under 920px the page is one column and the cards after the demo scroll by, not stack */
  var narrow = matchMedia("(max-width: 920px)");
  var root = document.documentElement, $ = function (id) { return document.getElementById(id); };
  /* the theme: the button says what it switches to, and the choice is remembered */
  function isDark() { return root.getAttribute("data-theme") === "dark"; }
  function labelTheme() { $("theme").textContent = isDark() ? "Light" : "Dark"; }
  labelTheme();
  $("theme").addEventListener("click", function () {
    root.classList.add("switching");
    if (isDark()) root.removeAttribute("data-theme"); else root.setAttribute("data-theme", "dark");
    labelTheme();
    void root.offsetWidth; root.classList.remove("switching");
    try { localStorage.setItem("supervisor-theme", isDark() ? "dark" : "light"); } catch (e) {}
  });
  function setWords(el, text) {
    el.classList.remove("developing");
    el.innerHTML = text.split(" ").map(function (w, i) { return '<span class="w" style="--i:' + i + '">' + w + "</span>"; }).join(" ");
    void el.offsetWidth;
    if (!reduce) el.classList.add("developing");
  }
  function drawWave(el, key) {
    var n = 40, out = "", s = key.length * 31 + 7;
    for (var i = 0; i < n; i++) { s = (s * 9301 + 49297) % 233280; var r = s / 233280; var h = 18 + Math.round(70 * Math.abs(Math.sin(i / n * Math.PI)) * (0.45 + 0.55 * r)); out += '<i style="--h:' + h + ';--i:' + i + '"></i>'; }
    el.innerHTML = out;
  }
  var CLIPS = {
    genz: "assets/voice/derek-genz-bro-lock-in.mp3", stern: "assets/voice/derek-stern-not-the-work.mp3", phone: "assets/voice/elise-gentle-phone-check-after.mp3",
    caught: "assets/voice/elise-genz-caught-in-4k.mp3", session: "assets/voice/derek-gentle-session-good-work.mp3",
    gentle2: "assets/voice/derek-gentle-come-on-back.mp3", mom2: "assets/voice/elise-mom-grounded.mp3", stern2: "assets/voice/elise-stern-wasting-time.mp3"
  };
  var audio = null, speaking = [], wait = null;
  /* A new sound stream starts cold, and laptop speakers fade a cold start in, which swallowed the
     first second of a line. So the first press anywhere opens one sound output that stays open with
     an inaudible signal while the page is in view, and every line plays through it: nothing ever
     starts cold again. A computer's very first line waits for its speakers to wake (under a second,
     the longest Safari lets a line start after a click); a phone's never waits. */
  var Ctx = window.AudioContext || window.webkitAudioContext, out = null, wokeAt = 0;
  var WAKE = matchMedia("(pointer: fine)").matches ? 900 : 0;
  function wake() {
    if (!Ctx) return;
    if (!out) {
      /* an iPhone plays the lines with its ring switch on silent too, as it would a video */
      if (navigator.audioSession) navigator.audioSession.type = "playback";
      out = new Ctx(); wokeAt = performance.now();
      var hum = out.createConstantSource(); hum.offset.value = 0.0001; hum.connect(out.destination); hum.start();
    }
    if (out.state === "suspended" && !document.hidden) { out.resume(); wokeAt = performance.now(); }
  }
  ["pointerdown", "keydown", "touchend", "click"].forEach(function (t) { addEventListener(t, wake, { capture: true, passive: true }); });
  document.addEventListener("visibilitychange", function () { if (!out) return; if (document.hidden) out.suspend(); else wake(); });
  function stop() {
    clearTimeout(wait);
    if (audio) audio.pause();
    speaking.forEach(function (r) { r.classList.remove("is-speaking"); r.querySelectorAll(".words .w").forEach(function (w) { w.classList.remove("on"); }); });
    audio = null; speaking = [];
  }
  /* captions: the words of the line that is playing light up as the clip runs, spread evenly over its length */
  function caption(a, row) {
    var words = row.querySelectorAll(".words .w");
    (function tick() {
      if (audio !== a) return;
      if (a.duration) { var k = Math.ceil((a.currentTime + 0.1) / a.duration * words.length); words.forEach(function (w, i) { w.classList.toggle("on", i < k); }); }
      if (!a.ended) setTimeout(tick, 40); /* a timer, not a frame: it keeps time in a background tab too */
    })();
  }
  function play(key, rows) {
    if (speaking.length && speaking[0] === rows[0]) return stop();
    stop();
    audio = new Audio(CLIPS[key]); speaking = rows;
    if (out) { out.createMediaElementSource(audio).connect(out.destination); if (out.state !== "running") out.resume(); } rows.forEach(function (r) { r.classList.add("is-speaking"); });
    if (!reduce) caption(audio, rows[0]);
    var done = function () { if (speaking[0] === rows[0]) stop(); };
    audio.addEventListener("ended", done); audio.addEventListener("error", done);
    var a = audio, left = out ? WAKE - (performance.now() - wokeAt) : 0;
    wait = setTimeout(function () { if (audio === a) a.play().catch(done); }, Math.max(0, left));
  }

  /* the eye on the promise card looks where the pointer is, within its socket */
  var eye = document.querySelector(".eye"), eyeSeen = false, winkTimer = null;
  /* the lid comes back by itself, whether or not the browser reports the animation's end */
  function wink() { eye.classList.remove("wink"); void eye.offsetWidth; eye.classList.add("wink"); clearTimeout(winkTimer); winkTimer = setTimeout(function () { eye.classList.remove("wink"); }, 400); }
  eye.addEventListener("click", wink);
  /* looking where the pointer is isn't motion for its own sake, so it stays on under "reduce motion" too */
  var px = 0, py = 0, lookFrame = 0;
  addEventListener("pointermove", function (e) { px = e.clientX; py = e.clientY; if (!lookFrame) lookFrame = requestAnimationFrame(function () { lookFrame = 0; lookAt(px, py); }); }, { passive: true });
  if ("IntersectionObserver" in window) new IntersectionObserver(function (es) { es.forEach(function (e) { eyeSeen = e.isIntersecting; }); }).observe(eye);
  else eyeSeen = true;
  function lookAt(x, y) {
    if (!eyeSeen) return;
    var r = eye.getBoundingClientRect(); if (!r.width) return;
    var dx = x - (r.left + r.width / 2), dy = y - (r.top + r.height / 2);
    var d = Math.hypot(dx, dy) || 1, m = Math.min(d / 40, 1) * 18;
    eye.querySelector(".look").style.transform = "translate(" + (dx / d * m) + "px," + (dy / d * m) + "px)";
  }
  /* ---- the fan: the front card says its line, then goes to the back of the hand ---- */
  var FANL = { Gentle: "Come on back, you were doing well.", Mom: "Close it, or you're grounded. Don't test me.", "Gen Z": "Bro, lock in.", Stern: "You're wasting your own time. Back to it." };
  var first = document.querySelector(".first");
  var fcards = Array.from(document.querySelectorAll(".fcard")), fanOrder = [0, 1, 2, 3], fanTimer = null, fanBox = $("fan"), held = false;
  fcards.forEach(function (c, i) {
    drawWave(c.querySelector(".wave"), c.dataset.tone);
    setWords(c.querySelector(".quote"), "\u201c" + FANL[c.dataset.tone] + "\u201d");
    /* a click is the only thing that makes a card speak: a back card comes to the front and
       speaks, the front card speaks again */
    c.addEventListener("click", function () {
      if (fanOrder[0] !== i) fanTo(i);
      play(c.dataset.clip, [c]);
    });
    c.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); c.click(); } });
  });
  function layoutFan(except) { fanOrder.forEach(function (idx, pos) { var c = fcards[idx]; if (c === except) return; c.classList.remove("r0", "r1", "r2", "r3"); c.classList.add("r" + pos); }); }
  function sayFront() { var c = fcards[fanOrder[0]]; setWords(c.querySelector(".quote"), "\u201c" + FANL[c.dataset.tone] + "\u201d"); }
  /* the front card drops below the hand while the others step forward, then slides from there
     into the back slot in one motion; it goes behind at the bottom, where it is furthest from the rest */
  function fanNext() {
    var front = fcards[fanOrder[0]];
    fanOrder.push(fanOrder.shift());
    /* one continuous motion: the others step forward as the front card drops, which keeps its spot until it is out of sight */
    layoutFan(front);
    front.classList.add("drop"); sayFront();
    setTimeout(function () {
      front.classList.remove("drop"); layoutFan();
    }, 360);
  }
  function fanTo(i) { while (fanOrder[0] !== i) { fanOrder.push(fanOrder.shift()); } layoutFan(); sayFront(); runFan(); }
  function runFan() { clearInterval(fanTimer); if (!reduce) fanTimer = setInterval(function () { if (!audio && !held && first.classList.contains("in")) fanNext(); }, 3800); }
  /* a hidden tab gets no frames, so the hand waits for it to come back */
  document.addEventListener("visibilitychange", function () { if (document.hidden) clearInterval(fanTimer); else runFan(); });
  /* a card that slips away between press and release, as the hand changes, still gets the click; Chrome puts a finger's click up to 15px from the finger */
  var pressed = null;
  document.addEventListener("pointerdown", function (e) { pressed = e; }, true);
  document.addEventListener("click", function (e) {
    var p = pressed, c = p && p.target.closest(".fcard"); pressed = null;
    if (c && !c.contains(e.target) && Math.hypot(e.clientX - p.clientX, e.clientY - p.clientY) < 30) { e.stopPropagation(); c.click(); }
  }, true);
  /* the hand holds still while a mouse is over it, and a press starts its count again */
  fanBox.addEventListener("pointerenter", function (e) { held = e.pointerType === "mouse"; });
  fanBox.addEventListener("pointerleave", function () { held = false; });
  fanBox.addEventListener("pointerdown", runFan);
  layoutFan(); runFan();

  /* ---- 2 · the demo ---- */
  var secs = 29 * 60 + 58;
  setInterval(function () {
    secs = secs > 0 ? secs - 1 : 45 * 60;
    var t = Math.floor(secs / 60) + ":" + String(secs % 60).padStart(2, "0") + " left";
    $("clock").textContent = t; $("clock2").textContent = t;
    $("c-bar").style.width = Math.round((1 - secs / (45 * 60)) * 100) + "%";
  }, 1000);
  var TABS = { yt: { title: "You opened YouTube.", who: "Derek said", line: "Bro, lock in.", clip: "genz" },
               rd: { title: "You opened Reddit.", who: "Derek said", line: "That isn't the work. Close it.", clip: "stern" } };
  var ORDER = ["session", "caught", "phone", "done"];
  var tabs = Array.from(document.querySelectorAll(".tab")), views = Array.from(document.querySelectorAll(".view"));
  var card = $("card"), corner = $("corner"), faces = { caught: $("f-caught"), done: $("f-done") };
  var state = "session", pending = null;
  function showTab(key) {
    tabs.forEach(function (t) { t.classList.toggle("front", t.dataset.tab === key); });
    views.forEach(function (v) { v.classList.toggle("on", v.dataset.view === key); });
  }
  /* the framed card is as tall as the face it shows; measured with every transition off */
  function face(which) {
    Object.keys(faces).forEach(function (k) { faces[k].hidden = k !== which; });
    var keepC = corner.style.transition, keepK = card.style.transition;
    corner.style.transition = "none"; card.style.transition = "none"; card.style.height = "auto";
    var h = faces[which].offsetHeight;
    void corner.offsetWidth; corner.style.transition = keepC; card.style.transition = keepK;
    card.style.height = h + "px";
  }
  function placeCorner() {
    if (!corner.classList.contains("centered")) { corner.style.transform = ""; return; }
    var scr = $("screen").getBoundingClientRect();
    var keep = corner.style.transition;
    corner.style.transition = "none"; corner.style.transform = "";
    var r = corner.getBoundingClientRect();
    void corner.offsetWidth; corner.style.transition = keep;
    var cx = scr.left + scr.width / 2, cy = scr.top + scr.height / 2;
    var cam = $("cam");
    if (cam.classList.contains("on")) {
      /* the webcam's resting place, from layout, since it may still be sliding in */
      var d = $("desk").getBoundingClientRect(), camTop = d.top + cam.offsetTop, camRight = d.left + cam.offsetLeft + cam.offsetWidth;
      var hits = cy + r.height / 2 > camTop && cx - r.width / 2 < camRight;
      if (hits) cy = camTop - scr.top >= r.height + 16 ? scr.top + (camTop - scr.top) / 2 : scr.top + 8 + r.height / 2;
    }
    var dx = cx - (r.left + r.width / 2);
    var dy = cy - (r.top + r.height / 2);
    corner.style.transform = "translate(" + Math.round(dx) + "px," + Math.round(dy) + "px)";
  }
  function currentFace() { return state === "done" ? "done" : "caught"; }
  addEventListener("resize", function () { placeCorner(); if (state !== "session") face(currentFace()); });
  corner.addEventListener("transitionend", function (e) { if (e.propertyName === "width" && corner.classList.contains("centered")) placeCorner(); });
  function apply(next, opts) {
    opts = opts || {};
    clearTimeout(pending); pending = null;
    state = next;
    var tab = opts.tab || (next === "caught" ? "yt" : "docs");
    showTab(tab);
    $("cam").classList.toggle("on", next === "phone");
    /* the screen steps back a little whenever the card is speaking to you */
    $("screen").classList.toggle("dim", next !== "session");
    corner.classList.toggle("centered", next !== "session");
    corner.classList.toggle("framed", next !== "session");
    $("c-actions").hidden = next === "done";
    $("allow").hidden = next === "phone";
    if (next === "session") { stop(); }
    if (next === "caught") {
      var t = TABS[tab];
      $("kicker").textContent = "Distraction"; $("c-title").textContent = t.title; $("c-who").textContent = t.who;
      setWords($("c-line"), "“" + t.line + "”");
      card.className = "card on-color caught"; face("caught");
      stop(); if (opts.speak) play(t.clip, [$("c-voice")]);
    }
    if (next === "phone") {
      $("kicker").textContent = "Phone in view"; $("c-title").textContent = "Your phone is out."; $("c-who").textContent = "Elise said";
      setWords($("c-line"), "“Put the phone down for a bit, you can check it after.”");
      card.className = "card on-color phone"; face("caught"); stop();
    }
    if (next === "done") {
      card.className = "card on-color done"; face("done"); stop();
      faces.done.classList.remove("drawn"); void faces.done.offsetWidth;
      requestAnimationFrame(function () { faces.done.classList.add("drawn"); });
    }
    placeCorner();
    document.querySelectorAll(".slide").forEach(function (s) {
      var on = s.dataset.slide === next;
      s.classList.toggle("out", !on && ORDER.indexOf(s.dataset.slide) < ORDER.indexOf(next));
      s.classList.toggle("on", on);
    });
  }
  tabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      var key = tab.dataset.tab;
      if (key === "docs") return apply("session");
      showTab(key); clearTimeout(pending);
      pending = setTimeout(function () { apply("caught", { tab: key, speak: true }); }, reduce ? 0 : 650);
    });
  });
  $("back").addEventListener("click", function () { apply("session"); });
  $("allow").addEventListener("click", function () { apply("session"); });
  $("c-orb").addEventListener("click", function () {
    if (state === "phone") return play("phone", [$("c-voice")]);
    var key = tabs.filter(function (t) { return t.classList.contains("front"); })[0].dataset.tab;
    if (TABS[key]) play(TABS[key].clip, [$("c-voice")]);
  });
  var scene = $("scene");
  function scrollState() {
    var top = scene.offsetTop, len = scene.offsetHeight - innerHeight;
    var p = Math.max(0, Math.min(0.9999, (scrollY - top) / len));
    return ORDER[Math.floor(p * ORDER.length)];
  }
  function onScroll() {
    var next = scrollState();
    if (next !== state) apply(next);
    arrivals();
  }

  /* ---- 3 · the voice: the recording fills, the voice is built, the four ways to talk arrive; then again ---- */
  var recbox = $("recbox"), tape = $("tape"), recT = null, recBars = 40;
  /* each bar is new as it arrives: a random height, loudest in the middle of the take */
  function addBar(i) { var h = 18 + Math.round(70 * Math.abs(Math.sin((i + 1) / recBars * Math.PI)) * (0.4 + 0.6 * Math.random())); var b = document.createElement("i"); b.style.setProperty("--h", h); tape.appendChild(b); }
  function recReset() { clearTimeout(recT); recbox.className = "pane recbox"; tape.innerHTML = ""; $("rec-t").textContent = "0:00"; $("rec-state").textContent = "Ready to record"; }
  function recRun() {
    recReset(); recbox.classList.add("live"); $("rec-state").textContent = "Recording";
    var i = 0, step = 150; /* twenty seconds, told in six */
    (function tick() {
      if (i < recBars) { addBar(i); i++; $("rec-t").textContent = "0:" + String(Math.round(i / recBars * 20)).padStart(2, "0"); recT = setTimeout(tick, step); return; }
      recbox.classList.remove("live"); recbox.classList.add("building"); $("rec-state").textContent = "Building the voice";
      recT = setTimeout(function () { recbox.classList.remove("building"); recbox.classList.add("ready"); $("rec-state").textContent = "Ready to speak"; recT = setTimeout(recRun, 4200); }, 1400);
    })();
  }
  $("rec-orb").addEventListener("click", function () { if (!reduce) recRun(); });
  if (reduce) { recbox.classList.add("ready"); for (var rb = 0; rb < recBars; rb++) addBar(rb); $("rec-t").textContent = "0:20"; $("rec-state").textContent = "Ready to speak"; }
  document.querySelectorAll(".vrow .words").forEach(function (el) { setWords(el, el.textContent); el.classList.remove("developing"); });
  document.querySelectorAll(".vrow").forEach(function (r) {
    r.addEventListener("click", function () { play(r.dataset.clip, [r]); });
    r.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); r.click(); } });
  });

  /* ---- 5 · get it ---- */
  var isMac = /Mac/.test(navigator.platform || navigator.userAgent) && navigator.maxTouchPoints < 2;
  function pickOS(os) {
    document.querySelectorAll(".os .vcard").forEach(function (c) { c.classList.toggle("on", c.dataset.os === os); });
    $("way-mac").hidden = os !== "mac"; $("way-win").hidden = os !== "win";
  }
  pickOS(isMac ? "mac" : "win");
  document.querySelectorAll(".os .vcard").forEach(function (c) { c.addEventListener("click", function () { pickOS(c.dataset.os); setTimeout(tail, 0); }); });
  /* each install line has its own Copy */
  document.querySelectorAll("[data-copy]").forEach(function (b) {
    b.addEventListener("click", function () {
      var code = $(b.dataset.copy), say = function (t) { b.textContent = t; setTimeout(function () { b.textContent = "Copy"; }, 1600); };
      /* when the browser won't write to the clipboard, the line is selected so it can be copied by hand */
      (navigator.clipboard ? navigator.clipboard.writeText(code.textContent) : Promise.reject()).then(function () { say("Copied"); }, function () { getSelection().selectAllChildren(code); say("Selected"); });
    });
  });

  /* the stacked cards: contents rise once as a card arrives; a card loses its shadow once the
     next one has covered it; the voice starts talking when its card is in */
  var sheets = Array.from(document.querySelectorAll(".deal"));
  /* the hand leans to the right; if the lean would reach past the first screen's edge, the whole
     hand slides left by that much, so no card is ever cut off. The cards turn into place and take
     turns at the front, so an unseen one that is already in the last place is measured instead */
  function fitFan() {
    if (!fanBox || innerWidth <= 920) { if (fanBox) fanBox.style.transform = ""; return; }
    fanBox.style.transform = "";
    var last = fcards[0].cloneNode(); last.className = "fcard r3"; last.style.visibility = "hidden"; fanBox.appendChild(last);
    var edge = innerWidth - 12, right = last.getBoundingClientRect().right;
    last.remove();
    if (right > edge) fanBox.style.transform = "translateX(" + Math.round(edge - right) + "px)";
  }
  fitFan(); addEventListener("resize", fitFan); if (document.fonts) document.fonts.ready.then(function () { fitFan(); tail(); });
  function tail() {
    var last = sheets[sheets.length - 1], foot = document.querySelector("footer").offsetHeight;
    /* each row parks centred in the window (with the footer's height counted in, so the last
       row and the credit line read as one centred group); the page ends there */
    /* never under the bar: 72px of bar, 18px of soft edge, 14px of air */
    var top = function (el) { return Math.max(104, Math.round((innerHeight - el.offsetHeight - foot) / 2)); };
    sheets.forEach(function (el) { el.style.setProperty("--top", top(el) + "px"); });
    /* whatever is left under the group once the last row parks at its top; when the row is
       clamped to the bar that is less than the room above it, and the page must end there, not
       push the row up under the bar */
    document.querySelector("footer").style.marginBottom = (narrow.matches ? 24 : Math.max(24, innerHeight - top(last) - last.offsetHeight - foot)) + "px";
  }
  tail(); addEventListener("resize", tail);
  /* the bar's grid lines up with the page's grid whatever the scroll position */
  var bar = document.querySelector("header");
  var h1 = document.querySelector(".hero h1");
  function alignBar() { bar.style.setProperty("--sy", (-(scrollY % 18)) + "px"); bar.classList.toggle("tagged", h1.getBoundingClientRect().bottom < 72); }
  var scrollFrame = 0;
  addEventListener("scroll", function () { if (!scrollFrame) scrollFrame = requestAnimationFrame(function () { scrollFrame = 0; onScroll(); alignBar(); }); }, { passive: true });
  alignBar();
  /* a card is "in" while any of it is on screen, so its arrival replays on the way back up */
  function arrivals() {
    sheets.forEach(function (el, i) {
      var r = el.getBoundingClientRect(), was = el.classList.contains("in");
      var now = was ? r.bottom > 0 && r.top < innerHeight : r.top < innerHeight * 0.66 && r.bottom > 0;
      if (now !== was) {
        el.classList.toggle("in", now);
        if (el.id === "voice-screen" && !reduce) { if (now) recRun(); else recReset(); }
      }
      /* covered once the next row has slid over it, or once the end of the stack has pushed it
         up past its parking spot (a tall row under a short last one) */
      var next = sheets[i + 1], park = parseFloat(el.style.getPropertyValue("--top")) || 0;
      el.classList.toggle("covered", !narrow.matches && !!next && (next.getBoundingClientRect().top <= r.top + r.height / 2 || (park && r.top < park - 2)));
    });
    var hero = first.querySelector(".hero").getBoundingClientRect();
    first.classList.toggle("in", hero.bottom > 0);
  }
  onScroll();
})();
