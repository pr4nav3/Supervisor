// live.mjs: the real address, opened as a visitor would. Only loads the page and presses the cards and the theme button; sends nothing.
import * as pw from "playwright"; import fs from "node:fs"; import {spawn} from "node:child_process";
const site="https://supervisorfocus.com/", engine=process.env.ENGINE; fs.mkdirSync("pictures",{recursive:true});
const own=await pw[engine].launch(engine==="chromium"?{ignoreDefaultArgs:["--mute-audio"]}:{}); console.log(engine,own.version());
const sleep=ms=>new Promise(d=>setTimeout(d,ms)); let bad=0; const say=(ok,...x)=>{if(!ok)bad++; console.log(ok?"  ok   ":"  WRONG",...x);};
// what comes out of the machine's silent speaker: the loudest sample, 0 to 1
function listen(){const p=spawn("parec",["-d","quiet.monitor","--format=s16le","--rate=22050","--channels=1","--latency-msec=50"]), parts=[]; p.stdout.on("data",b=>parts.push(b));
 return async()=>{p.kill(); await sleep(50); const b=Buffer.concat(parts); let m=0,loud=0; for(let i=0;i+1<b.length;i+=2){const v=Math.abs(b.readInt16LE(i)); if(v>m)m=v; if(v>650)loud++;} return {peak:+(m/32768).toFixed(4),heard:b.length/44100,loud};};}
const cards=`[...document.querySelectorAll('.fcard')].map(e=>{const r=e.getBoundingClientRect();return {tone:e.dataset.tone,place:+e.className.match(/\\br(\\d)/)[1],left:Math.round(r.left),right:Math.round(r.right)}})`;
const room="document.documentElement.clientWidth";
for(const theme of ["light","dark"]) for(const [w,h] of [[1440,900],[1100,800],[1024,768],[390,844]]){
 const name=`${engine}-${theme}-${w}`; console.log(`${theme} ${w}x${h}`);
 const ctx=await own.newContext({viewport:{width:w,height:h},colorScheme:theme}), page=await ctx.newPage(), said=[], lost=[], got=[];
 page.on("console",m=>{if(["error","warning"].includes(m.type()))said.push(m.type()+": "+m.text());}); page.on("pageerror",e=>said.push("page error: "+e));
 page.on("requestfailed",r=>lost.push(r.url()+" "+r.failure()?.errorText)); page.on("response",r=>{got.push(r.status()+" "+r.url().replace(site,"/")); if(r.status()>=400)lost.push(r.status()+" "+r.url());});
 const fits=async when=>{const c=await page.evaluate(cards), r=await page.evaluate(room); say(c.length===4&&c.every(x=>x.right<=r&&x.left>=0),when+": cards from",Math.min(...c.map(x=>x.left)),"to",Math.max(...c.map(x=>x.right)),"of",r);};
 const shot=what=>page.screenshot({path:`pictures/${name}-${what}.png`,animations:"allow"});
 const r=await page.goto(site,{waitUntil:"load"}); say(r.status()===200&&page.url()===site,"answered",r.status(),page.url());
 await sleep(1400); await fits("at rest"); await shot("1-rest");
 say(await page.evaluate("document.fonts.check('16px Inter')||[...document.fonts].some(f=>f.status==='loaded')"),"the page's own font is in");
 // the front card, then the one at the very back, each pressed where it can be seen
 for(const place of [0,3]){
  const quiet=listen(); await sleep(400); const before=await quiet();
  const hear=listen(); await sleep(250);
  const at=await page.evaluate(p=>{const e=document.querySelector(".fcard.r"+p), r=e.getBoundingClientRect(); for(let y=r.top+8;y<r.bottom;y+=6)for(let x=r.right-8;x>r.left;x-=6){const t=document.elementFromPoint(x,y); if(t&&e.contains(t))return [x,y,e.dataset.tone];} return null;},place);
  if(!at){say(false,"no place to press on card",place);await hear();continue;}
  await page.mouse.click(at[0],at[1]); const t0=Date.now();
  const speaks=await page.evaluate(()=>document.querySelector(".fcard.is-speaking")?.dataset.tone); await sleep(1500); if(place)await shot("2-speaking");
  let lit=0,all=1; while(Date.now()-t0<15000){const s=await page.evaluate(()=>{const c=document.querySelector(".fcard.is-speaking");return c&&[c.querySelectorAll(".words .w.on").length,c.querySelectorAll(".words .w").length]}); if(!s)break; if(s[0]>=lit)[lit,all]=s; await sleep(40);}
  const long=(Date.now()-t0)/1000, out=await hear();
  say(speaks===at[2]&&lit===all&&long<14&&out.peak>.05&&out.loud>2000&&before.peak<.01,`pressed ${at[2]} (place ${place}): ${speaks||"nobody"} speaks for ${long.toFixed(1)} s, ${lit} of ${all} words lit, loudest ${out.peak} (before the press ${before.peak})`);
  await sleep(900); await fits("after pressing it");
 }
 const look=()=>page.evaluate(()=>[document.documentElement.getAttribute("data-theme")||"light",document.querySelector("#theme").textContent,getComputedStyle(document.body).backgroundColor,getComputedStyle(document.querySelector("h1")).color]);
 const other=theme==="light"?"dark":"light", word=t=>t==="dark"?"Light":"Dark", a=await look(); await page.click("#theme"); await sleep(400); const b=await look(); await shot("3-other-theme");
 say(a[0]===theme&&a[1]===word(theme)&&b[0]===other&&b[1]===word(other)&&a[3]!==b[3],"theme button:",a.join(" "),"->",b.join(" "));
 if(w===1440){await page.reload(); say((await look())[0]===other,"the choice is remembered"); await page.click("#theme"); say((await look())[0]===theme,"and it goes back");}
 say(!said.length,"console:",said.join(" | ")||"nothing"); say(!lost.length,"missing or failed:",lost.join(" | ")||"none"); console.log("        files:",[...new Set(got)].join(", ")); await ctx.close();
}
console.log(bad?"WRONG in "+bad:"ALL FINE"); await own.close(); process.exit(bad?1:0);
