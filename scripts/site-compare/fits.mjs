// fits.mjs: is the page with the hand's fix, freshly loaded, where today's page puts itself once it has come to rest and been resized?
// meant = the page without the fix, at rest, after one resize; fixed = with the fix, as loaded; today = without it, as loaded.
import {serve,serving,browser} from "./cdp.mjs"; import fs from "node:fs";
fs.mkdirSync("pictures",{recursive:true});
const b=await browser(process.cwd()+"/prof-fits-"+Date.now(),9500+Math.floor(Math.random()*400));
const late=await serve("late"), fan=await serve("fan"), who={meant:late,again:late,fixed:fan,today:late}; let n=0,bad=0,caught=0;
serving.edit={"index.html":t=>t.replaceAll("inter-variable.woff2","inter-variable.woff2?"+n).replaceAll('"styles.css"',`"styles.css?${n}"`),"styles.css":t=>t.replaceAll("inter-variable.woff2","inter-variable.woff2?"+n)};
await b.send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:"no-preference"},{name:"prefers-color-scheme",value:"light"}]});
// place and turn of the four cards and of everything beside them
const read=`JSON.stringify((()=>{const o={},add=(k,e)=>{const r=e.getBoundingClientRect(),c=getComputedStyle(e);const m=new DOMMatrix(c.transform);o[k]=[r.left,r.top,r.right,r.bottom,Math.atan2(m.b,m.a)*180/Math.PI].map(x=>+x.toFixed(3));};
 document.querySelectorAll('.fcard').forEach(e=>{add(e.dataset.tone,e);o[e.dataset.tone].push(+e.className.match(/\\br(\\d)/)[1]);add(e.dataset.tone+' play button',e.querySelector('.orb-core'));add(e.dataset.tone+' line',e.querySelector('.quote'));});
 for(const s of ['#fan','.brand','#theme','.hero','.hero h1','.hero p','.cta .btn','.fine','.scene'])add(s,document.querySelector(s));
 o.page=[document.documentElement.scrollWidth,document.documentElement.scrollHeight,document.querySelectorAll('.fcard').length];return o})())`;
const front="[...document.querySelectorAll('.fcard')].findIndex(c=>c.classList.contains('r0'))";
const shot=async f=>fs.writeFileSync("pictures/"+f+".png",Buffer.from((await b.send("Page.captureScreenshot")).result.data,"base64"));
const visit=async(name,w,h,pic)=>{const got={}; await b.size(w,h); await b.go(who[name].url+"?"+(++n)); await b.sleep(1300);
 if(name==="meant"||name==="again"){await b.ev("void dispatchEvent(new Event('resize'))"); await b.sleep(200);}
 got["at rest"]=JSON.parse(await b.ev(read)); if(pic)await shot(`${pic}-${name}`);
 await b.ev(`new Promise(d=>{const f=${front};const t=setInterval(()=>{if(${front}!==f){clearInterval(t);d(0)}},20)})`); await b.sleep(1300); got["after one change of the front card"]=JSON.parse(await b.ev(read));
 await b.ev("void document.querySelector('.fcard.r2').click()"); await b.sleep(1300); got["after pressing a card"]=JSON.parse(await b.ev(read)); return got;};
const off=(a,c)=>{let most=0,where=""; for(const k in a)a[k].forEach((x,i)=>{const d=Math.abs(x-c[k][i])*(i===4?10:1); if(d>most){most=d;where=k;}}); return [+most.toFixed(3),where];}; // a tenth of a degree counts as a pixel
for(const js of [0,400]) for(const [w,h] of js?[[1024,768]]:[[1440,900],[1280,800],[1100,800],[1024,768],[920,800],[768,1024],[390,844]]){ serving.wait={"site.js":js}; const all={};
 for(let k=0;k<3;k++) for(const name in who) (all[name]??=[]).push(await visit(name,w,h,k||js?"":`hand-${w}`));
 for(const name of ["again","fixed","today"]) for(const when in all.meant[0]){const d=all[name].map((g,k)=>off(all.meant[k][when],g[when])); const worst=Math.max(...d.map(x=>x[0]));
  console.log(`${w}x${h}${js?" script held "+js+" ms":""}`,name.padEnd(5),when+":",worst<=1?"same, off by at most "+worst+" px":"OFF by "+d.map(x=>x[0]+" ("+x[1]+")").join(", "));
  if(name!=="today"&&worst>1)bad++; if(name==="today"&&js&&worst>1)caught++;}
 console.log(`${w}x${h}`,"hand moved by",JSON.stringify(all.meant[0]["at rest"]["#fan"].slice(0,4)),"cards end at",Math.max(...["Gentle","Mom","Gen Z","Stern"].map(t=>all.fixed[0]["at rest"][t][2])),"of",w);}
if(!caught){bad++;console.log("WRONG: today's cut-off card isn't noticed when the script is late");}
console.log(bad?"DIFFERENT in "+bad:"SAME everywhere, to within a pixel","page errors",b.errs); await b.kill(); process.exit(bad||b.errs.length?1:0);
