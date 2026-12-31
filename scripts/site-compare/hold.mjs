// hold.mjs: the hand holds still under a mouse and starts its count again at a press. now = main, held = with that; which card speaks for a press around a change?
import * as pw from "playwright"; import {serve} from "./cdp.mjs"; import fs from "node:fs"; fs.mkdirSync("pictures",{recursive:true});
const engine=process.env.ENGINE, own=await pw[engine].launch(engine==="chromium"?{ignoreDefaultArgs:["--mute-audio"]}:{}), sleep=ms=>new Promise(d=>setTimeout(d,Math.max(0,ms))); console.log(engine,own.version());
let bad=0; const judge=(name,ok)=>{if(name==="held"&&!ok)bad++; return ok?"ok   ":name==="held"?"WRONG":"(now)";}, rest={};
for(const name of ["now","held"]) for(const touch of [false,true]){ const site=await serve(name), errs=[];
 const ctx=await own.newContext({viewport:touch?{width:390,height:844}:{width:1280,height:800},hasTouch:touch,colorScheme:"light"}), page=await ctx.newPage(), cdp=engine==="chromium"&&touch?await ctx.newCDPSession(page):null; page.on("pageerror",e=>errs.push(String(e)));
 const who=`${name.padEnd(4)} ${touch?"touch 390 ":"mouse 1280"}`, out=(ok,...x)=>console.log(judge(name,ok),who,...x);
 await page.goto(site.url); await sleep(1500); rest[name+touch]=await page.screenshot({animations:"allow"}); fs.writeFileSync(`pictures/${name}-${touch?390:1280}.png`,rest[name+touch]);
 await page.evaluate(()=>{window.turns=[]; window.downs=[]; window.spoke=[]; const now=()=>performance.now();
  for(const c of document.querySelectorAll(".fcard")){let d=false,s=false; new MutationObserver(()=>{const d2=c.classList.contains("drop"),s2=c.classList.contains("is-speaking"); if(d2&&!d)turns.push(now()); if(s2&&!s)spoke.push(c.dataset.tone); d=d2;s=s2;}).observe(c,{attributes:true,attributeFilter:["class"]});}
  addEventListener("pointerdown",e=>downs.push({card:e.target.closest(".fcard")?.dataset.tone||"no card",at:now()}),true);
  window.fronts=[]; setInterval(()=>{const f=document.querySelector(".fcard.drop")||document.querySelector(".fcard.r0"); fronts.push([now(),f?.dataset.tone]); if(fronts.length>400)fronts.shift();},16);});
 const mid=await page.evaluate(()=>{const r=document.querySelector(".fcard.r0").getBoundingClientRect();return [r.left+r.width*.4,r.top+r.height*.6]}), away=[4,4];
 const quiet=()=>page.waitForFunction(()=>!document.querySelector(".is-speaking"),null,{timeout:20000}), settle=async()=>{await quiet(); await page.evaluate("turns.length=0"); await page.waitForFunction("turns.length>0",null,{timeout:20000});};
 const ago=()=>page.evaluate("performance.now()-turns.at(-1)");
 const press=async hold=>{ if(!touch){await page.mouse.move(...mid); await sleep(25); await page.mouse.down(); await sleep(hold); await page.mouse.up();}
  else if(cdp){await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[{x:mid[0],y:mid[1]}]}); await sleep(hold); await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});} else await page.touchscreen.tap(...mid);};
 for(let k=0;k<(name==="held"?2:1);k++) for(const ms of [-300,-120,-60,-20,20,80,140,200,260,320,400,500]){
  await settle(); const change=await page.evaluate("turns.at(-1)"); await page.evaluate("downs.length=0;spoke.length=0"); const aim=ms<0?3800+ms:ms; await sleep(aim-(touch?0:30)-await ago()); await press(90); await sleep(120);
  const r=await page.evaluate(()=>{const d=downs.at(-1); return {card:d?.card,at:d?.at,seen:fronts.filter(f=>f[0]<=d?.at-200).at(-1)?.[1],turned:turns.filter(t=>t>d?.at-1&&t<d?.at+100).length,spoke:spoke.join("+")||"nobody"};}); const w=Math.round(r.at-change);
  out(r.spoke===r.card,`press ${w>1900?w-3800:w} ms from a change: under it ${r.card}, speaks ${r.spoke}`,r.seen===r.spoke?"":`(0.2 s earlier ${r.seen} was in front)`,r.turned?"the hand turned during the press":""); if(!touch)await page.mouse.move(...away);}
 const count=async ms=>{await page.evaluate("turns.length=0"); await sleep(ms); return page.evaluate("turns.length");}, next=async()=>{const t=await page.evaluate("turns.length=0,performance.now()"); await page.waitForFunction("turns.length>0",null,{timeout:12000}).catch(()=>{}); return Math.round(await page.evaluate("(turns[0]||NaN)")-t);};
 if(!touch){
  await settle(); await sleep(900); const front=await page.evaluate("document.querySelector('.fcard.r0').dataset.tone"); await page.mouse.move(...mid); const n=await count(9500); await page.evaluate("spoke.length=0"); await press(90); await sleep(100); const s=await page.evaluate("spoke.join()"); out(n===0&&s===front,`resting on ${front} for 9.5 s: ${n} turns, then pressed: ${s} speaks`);
  await quiet(); const m=await count(9500); out(m===0,`the mouse stays after the click, line over: ${m} turns in 9.5 s`); await page.mouse.move(...away); const a=await next(), b=await next(); out(a<=3900&&Math.abs(b-3800)<150,`the mouse leaves: next turn after ${a} ms, the one after that ${b} ms later`);
  await settle(); await page.mouse.move(...mid); await sleep(50); await page.mouse.move(...away); const c=await count(9500); out(c>=2,`only brushed by the mouse: ${c} turns in the next 9.5 s`);
 } else {
  const after=async what=>{await quiet(); const n=await count(9500); out(n>=2,`${what}: ${n} turns in the 9.5 s after`);};
  await settle(); await sleep(900); await press(90); await sleep(200); await after("a tap on the front card, line over");
  await settle(); await sleep(900); const back=await page.evaluate(()=>{const e=document.querySelector(".fcard.r3"), r=e.getBoundingClientRect(); for(let y=r.top+40;y<r.bottom;y+=6)for(let x=r.right-20;x>r.left;x-=6){if(e.contains(document.elementFromPoint(x,y)))return [x,y,e.dataset.tone];}}); await page.evaluate("spoke.length=0"); await page.touchscreen.tap(back[0],back[1]); await sleep(200); const s=await page.evaluate("spoke.join()"); out(s===back[2],`a tap on the last card, ${back[2]}: ${s||"nobody"} speaks`); await after("a tap on the last card, line over");
  for(let i=0;i<3;i++){await settle(); await sleep(900); await press(90); await sleep(200);} await after("three taps, one after the other");
  if(cdp){await settle(); await press(6000); await sleep(200); await after("a finger held for 6 s"); await settle(); await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[{x:mid[0],y:mid[1]}]}); for(let y=0;y<60;y+=6){await cdp.send("Input.dispatchTouchEvent",{type:"touchMove",touchPoints:[{x:mid[0],y:mid[1]-y}]}); await sleep(16);} await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]}); await after("a swipe that scrolls from the hand");}
 }
 out(!errs.length,"page errors:",errs.join(" | ")||"none"); await ctx.close(); site.close();
}
for(const t of [false,true]){const same=rest["now"+t].equals(rest["held"+t]); if(!same)bad++; console.log(same?"ok   ":"WRONG","first screen at rest,",t?390:1280,"px: now and held",same?"are the same picture":"DIFFER");}
console.log(bad?"WRONG in "+bad:"ALL FINE"); await own.close(); process.exit(bad?1:0);
