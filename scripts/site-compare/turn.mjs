// turn.mjs: does the hand change under the pointer, what does a press right around a change do, and do the words light up?
import * as pw from "playwright"; import {serve,serving} from "./cdp.mjs";
const engine=process.env.ENGINE, own=await pw[engine].launch(engine==="chromium"?{ignoreDefaultArgs:["--mute-audio"]}:{}), sleep=ms=>new Promise(d=>setTimeout(d,ms)); console.log(engine,own.version());
const held=t=>{const a='if (!audio && first.classList.contains("in")) fanNext();', b='layoutFan(); runFan();\n'; t=t.replaceAll("\r\n","\n"); if(t.split(a).length!==2||t.split(b).length!==2)throw new Error("the lines to change aren't there");
 return t.replace(a,'if (!audio && first.classList.contains("in") && !(canHover.matches && $("fan").matches(":hover"))) fanNext();').replace(b,'var canHover = matchMedia("(hover: hover)");\n  $("fan").addEventListener("pointerdown", runFan);\n  '+b);};
const before=await serve("before"), now=await serve("now"), idea=await serve("idea"), fs=await import("node:fs"); fs.writeFileSync("idea/site.js",held(fs.readFileSync("idea/site.js","utf8")));
for(const [name,site] of [["before today",before],["now",now],["with the idea",idea]]) for(const touch of [false,true]){
 const ctx=await own.newContext({viewport:touch?{width:390,height:844}:{width:1280,height:800},hasTouch:touch,colorScheme:"light"}), page=await ctx.newPage(), who=`${name}, ${touch?"touch 390":"mouse 1280"}:`;
 await page.goto(site.url); await sleep(1500);
 await page.evaluate(()=>{window.turns=[]; window.hits=[]; window.log=[]; const cs=[...document.querySelectorAll(".fcard")]; for(const c of cs)new MutationObserver(()=>{if(c.classList.contains("drop")&&turns.at(-1)?.gone!==c.dataset.tone)turns.push({gone:c.dataset.tone,at:performance.now()});}).observe(c,{attributes:true,attributeFilter:["class"]});
  addEventListener("click",e=>hits.push(e.target.closest(".fcard")?.dataset.tone||"no card"),true);
  let on=null; setInterval(()=>{const c=document.querySelector(".fcard.is-speaking"); if(c){if(!on||on.tone!==c.dataset.tone){on={tone:c.dataset.tone,from:performance.now(),lit:0,of:c.querySelectorAll(".words .w").length,first:0,full:0};log.push(on);} const n=c.querySelectorAll(".words .w.on").length; if(n&&!on.first)on.first=Math.round(performance.now()-on.from); if(n===on.of&&!on.full)on.full=Math.round(performance.now()-on.from); on.lit=Math.max(on.lit,n); on.long=Math.round(performance.now()-on.from);} else on=null;},8);});
 const mid=await page.evaluate(()=>{const r=document.querySelector(".fcard.r0").getBoundingClientRect();return [r.left+r.width*.4,r.top+r.height*.6]}), away=[4,4];
 console.log(who,"can hover:",await page.evaluate("matchMedia('(hover: hover)').matches"),"fine pointer:",await page.evaluate("matchMedia('(pointer: fine)').matches"));
 if(!touch)await page.mouse.move(...mid); await page.evaluate("turns.length=0"); await sleep(9500); console.log(who,touch?"untouched for 9.5 s":"pointer resting on the front card for 9.5 s","-> the hand changed",await page.evaluate("turns.length"),"times");
 if(!touch)await page.mouse.move(...away);
 const settle=async()=>{await page.waitForFunction(()=>!document.querySelector(".is-speaking"),null,{timeout:20000}); await page.evaluate("turns.length=0"); await page.waitForFunction("turns.length>0",null,{timeout:20000});};
 const press=()=>touch?page.touchscreen.tap(...mid):page.mouse.click(...mid);
 const seen="document.querySelector('.fcard.is-speaking')?.dataset.tone||'nobody'";
 // a press aimed at the card that was in front, so long after the change began
 const row=[]; for(const ms of [0,100,200,300,450]){await settle(); const gone=await page.evaluate("turns.at(-1).gone"); const t=await page.evaluate("performance.now()-turns.at(-1).at"); await sleep(Math.max(0,ms-t)); const when=Math.round(await page.evaluate("performance.now()-turns.at(-1).at")); await press(); await sleep(60); const s=await page.evaluate(seen); row.push(`${when} ms: ${s==="nobody"?"NOBODY speaks":s===gone?"the card aimed at":"the next card"}`);}
 console.log(who,"press after a change began ->",row.join(" | "));
 // finger or button down just before the change, up just after it
 if(!touch){const got=[]; for(let k=0;k<3;k++){await settle(); await page.mouse.move(...mid); const w=await page.evaluate("3800-(performance.now()-turns.at(-1).at)-60"); await page.evaluate("turns.length=0;hits.length=0"); await sleep(w); await page.mouse.down(); await sleep(200); await page.mouse.up(); await sleep(60); got.push(`${await page.evaluate("turns.length")?"changed in between":"did not change"}, landed on ${await page.evaluate("hits.join()")||"nothing"}, ${await page.evaluate(seen)} speaks`); await page.mouse.move(...away);} console.log(who,"held 200 ms across a change ->",got.join(" | "));}
 // the words, read by the page itself every 8 ms: each card pressed twice while it is in front
 await page.evaluate("log.length=0"); for(let k=0;k<8;k++){await settle(); await sleep(700); await press(); await sleep(200);} await page.waitForFunction(()=>!document.querySelector(".is-speaking"),null,{timeout:20000});
 console.log(who,"words ->",(await page.evaluate("log")).map(l=>`${l.tone} ${l.lit}/${l.of} (first at ${l.first}, all at ${l.full}, over at ${l.long} ms)`).join(" | ")); await ctx.close();
}
await own.close(); process.exit(0);
