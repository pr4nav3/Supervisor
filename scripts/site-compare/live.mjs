// live.mjs: the real address, opened as a visitor would. Only loads the page and presses the cards and the theme button; sends nothing.
import * as pw from "playwright"; import fs from "node:fs"; import {spawn} from "node:child_process";
const site=process.env.SITE||"https://supervisorfocus.com/", engine=process.env.ENGINE; fs.mkdirSync("pictures",{recursive:true});
const own=await pw[engine].launch(engine==="chromium"?{ignoreDefaultArgs:["--mute-audio"]}:{}); console.log(engine,own.version());
const sleep=ms=>new Promise(d=>setTimeout(d,ms)); let bad=0; const say=(ok,...x)=>{if(!ok)bad++; console.log(ok?"  ok   ":"  WRONG",...x);};
// what comes out of the machine's silent speaker: the loudest sample, 0 to 1
function listen(){const p=spawn("parec",["-d","quiet.monitor","--format=s16le","--rate=22050","--channels=1","--latency-msec=50"]), parts=[]; p.stdout.on("data",b=>parts.push(b));
 return async()=>{p.kill(); await sleep(50); const b=Buffer.concat(parts); let m=0,first=0,last=0; for(let i=0;i+1<b.length;i+=2){const v=Math.abs(b.readInt16LE(i)); if(v>m)m=v; if(v>400){first||=i/44100;last=i/44100;}} return {peak:+(m/32768).toFixed(4),first,last};};}
const cards=`[...document.querySelectorAll('.fcard')].map(e=>{const r=e.getBoundingClientRect();return {tone:e.dataset.tone,place:+e.className.match(/\\br(\\d)/)[1],left:Math.round(r.left),right:Math.round(r.right)}})`;
const room="document.documentElement.clientWidth";
for(const theme of ["light","dark"]) for(const [w,h] of process.env.SITE?[[1440,900]]:[[1440,900],[1100,800],[1024,768],[390,844]]){
 const name=`${engine}-${theme}-${w}`; console.log(`${theme} ${w}x${h}`);
 const ctx=await own.newContext({viewport:{width:w,height:h},colorScheme:theme}), page=await ctx.newPage(), said=[], lost=[], got=[];
 page.on("console",m=>{if(["error","warning"].includes(m.type()))said.push(m.type()+": "+m.text());}); page.on("pageerror",e=>said.push("page error: "+e));
 page.on("requestfailed",r=>lost.push(r.url()+" "+r.failure()?.errorText)); page.on("response",r=>{got.push(r.status()+" "+r.url().replace(site,"/")); if(r.status()>=400)lost.push(r.status()+" "+r.url());});
 const fits=async when=>{const c=await page.evaluate(cards), r=await page.evaluate(room); say(c.length===4&&c.every(x=>x.right<=r&&x.left>=0),when+": cards from",Math.min(...c.map(x=>x.left)),"to",Math.max(...c.map(x=>x.right)),"of",r);};
 const shot=what=>page.screenshot({path:`pictures/${name}-${what}.png`,animations:"allow"});
 const r=await page.goto(site,{waitUntil:"load"}); say(r.status()===200&&page.url()===site,"answered",r.status(),page.url());
 await sleep(1400); await fits("at rest"); await shot("1-rest");
 say(await page.evaluate("document.fonts.check('16px Inter')||[...document.fonts].some(f=>f.status==='loaded')"),"the page's own font is in");
 // the front card, then the one at the very back, each pressed in the middle of what can be seen of it, a second after the hand has changed by itself
 await page.evaluate(()=>{window.landed=[]; addEventListener("click",e=>landed.push(e.target.closest(".fcard")?.dataset.tone||e.target.tagName+"."+e.target.className),true);});
 const spots=place=>page.evaluate(p=>{const e=document.querySelector(".fcard.r"+p), r=e.getBoundingClientRect(), all=[]; for(let y=r.top;y<r.bottom;y+=4)for(let x=r.right;x>r.left;x-=4){const t=document.elementFromPoint(x,y); if(t&&e.contains(t))all.push([x,y]);}
  const few=all.filter((_,i)=>i%Math.ceil(all.length/200)===0), near=s=>few.filter(o=>Math.hypot(o[0]-s[0],o[1]-s[1])<20).length; let middle=few[0],most=0; for(const s of few){const n=near(s); if(n>most){most=n;middle=s;}} return {tone:e.dataset.tone,corner:all[0],middle};},place);
 const changed=async()=>{await page.evaluate(()=>new Promise(d=>{const f=()=>document.querySelector(".fcard.r0:not(.drop)")?.dataset.tone, was=f(), t=setInterval(()=>{if(document.querySelectorAll(".fcard.r3").length&&!document.querySelector(".fcard.drop")&&f()!==was){clearInterval(t);d();}},20);})); await sleep(1000);};
 const clip={Gentle:2.16,Mom:2.95,"Gen Z":1.49,Stern:2.76};
 for(const place of [0,3]){
  await changed(); const at=await spots(place), hear=listen(); await sleep(300); await page.evaluate(()=>{landed.length=0; window.lit=[0,1]; clearInterval(window.reading); reading=setInterval(()=>{const c=document.querySelector(".fcard.is-speaking"); if(c){const n=c.querySelectorAll(".words .w.on").length; if(n>=lit[0])lit=[n,c.querySelectorAll(".words .w").length];}},15);});
  const t0=Date.now(); await page.mouse.click(...at.middle); const took=(Date.now()-t0)/1000;
  const speaks=await page.evaluate(()=>document.querySelector(".fcard.is-speaking")?.dataset.tone); await sleep(900); if(place)await shot("2-speaking");
  while(Date.now()-t0<15000&&await page.evaluate("!!document.querySelector('.is-speaking')"))await sleep(40);
  const [lit,all]=await page.evaluate("lit");
  const long=(Date.now()-t0)/1000; await sleep(1200); const out=await hear();
  say(speaks===at.tone&&lit===all&&long<14&&out.peak>.05&&out.last-out.first>clip[at.tone]*.6,`pressed ${at.tone} (place ${place}), landed on ${await page.evaluate("landed.join()")}: ${speaks||"nobody"} speaks, ${lit} of ${all} words lit, over after ${long.toFixed(2)} s (the click itself ${took.toFixed(2)}), sound heard for ${(out.last-out.first).toFixed(2)} s of a ${clip[at.tone]} s line, loudest ${out.peak}`);
  await sleep(600); await fits("after pressing it");
 }
 // only told, not judged: a press on the outermost corner of the last card
 for(let k=0;k<2;k++){await changed(); const at=await spots(3); await page.evaluate("landed.length=0"); await page.mouse.click(...at.corner); console.log("        corner of",at.tone,"at",at.corner.map(x=>x.toFixed(2)).join(),"landed on",await page.evaluate("landed.join()"),"- whole pixels there:",await page.evaluate(([x,y])=>document.elementFromPoint(Math.round(x),Math.round(y))?.className,at.corner)); await page.waitForFunction(()=>!document.querySelector(".is-speaking"));}
 const look=()=>page.evaluate(()=>[document.documentElement.getAttribute("data-theme")||"light",document.querySelector("#theme").textContent,getComputedStyle(document.body).backgroundColor,getComputedStyle(document.querySelector("h1")).color]);
 const other=theme==="light"?"dark":"light", word=t=>t==="dark"?"Light":"Dark", a=await look(); await page.click("#theme"); await sleep(400); const b=await look(); await shot("3-other-theme");
 say(a[0]===theme&&a[1]===word(theme)&&b[0]===other&&b[1]===word(other)&&a[3]!==b[3],"theme button:",a.join(" "),"->",b.join(" "));
 say(!said.length,"console:",said.join(" | ")||"nothing"); const visit=said.length;
 if(w===1440){await page.reload(); say((await look())[0]===other,"the choice is remembered"); await page.click("#theme"); say((await look())[0]===theme,"and it goes back"); console.log("        reloading adds to the console:",said.slice(visit).join(" | ")||"nothing");}
 say(!lost.length,"missing or failed:",lost.join(" | ")||"none"); console.log("        files:",[...new Set(got)].join(", ")); await ctx.close();
}
console.log(bad?"WRONG in "+bad:"ALL FINE"); await own.close(); process.exitCode=bad?1:0;
