// pictures.mjs THEME: before and after in one browser, at three window sizes. Pictures to pictures/.
import {serve,browser} from "./cdp.mjs"; import fs from "node:fs"; import {createHash} from "node:crypto";
const theme=process.argv[2]; fs.mkdirSync("pictures",{recursive:true});
const sites={before:await serve("before"),after:await serve("after"),again:await serve("before")}; // "again" is before once more: what differs there is the machine, not the clean-up
const dir=process.cwd()+"/prof-pictures-"+theme+Date.now(); const b=await browser(dir,9500+Math.floor(Math.random()*400));
const out=(...a)=>console.log(a.map(x=>typeof x==="string"?x:JSON.stringify(x)).join(" "));
let motion="no-preference";
const media=()=>b.send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:motion},{name:"prefers-color-scheme",value:theme}]});
await b.send("Page.addScriptToEvaluateOnNewDocument",{source:`window.LOG=[];const _p=HTMLMediaElement.prototype.play;HTMLMediaElement.prototype.play=function(){LOG.push(this.src.split('/').pop());return _p.call(this)};
 let n=7;Math.random=()=>(n=(n*9301+49297)%233280)/233280;if(location.search.includes('still'))window.setInterval=()=>0;`});
const seek=p=>`(()=>{const e=document.getElementById('scene');scrollTo({top:e.offsetTop+(e.offsetHeight-innerHeight)*${p},behavior:'instant'});return 0})()`;
const st=`({popup:document.getElementById('corner').classList.contains('centered'),title:document.getElementById('c-title').textContent,front:document.querySelector('.tab.front').dataset.tab,speaking:document.getElementById('c-voice').classList.contains('is-speaking'),log:LOG})`;
const rec=`[document.getElementById('rec-state').textContent,document.getElementById('rec-t').textContent,document.getElementById('tape').children.length]`;
// the page measures itself again once the font is in and the hand has come to rest
const ready=async()=>{await b.ev("document.fonts.ready.then(()=>0)"); await b.sleep(900); await b.ev("dispatchEvent(new Event('resize'))"); await b.sleep(150);};
const shot=async f=>fs.writeFileSync("pictures/"+f+".png",Buffer.from((await b.send("Page.captureScreenshot")).result.data,"base64"));
// where the page parks its cards, load after load: it is measured once, before or after the font has come
const parks=`JSON.stringify([...document.querySelectorAll('.deal')].map(e=>e.style.getPropertyValue('--top')).concat(document.querySelector('footer').style.marginBottom))`;
await b.size(1440,900); for(let k=0;k<5;k++) for(const [name,s] of Object.entries(sites)){await b.go(s.url+"?still-park"+k); const raw=await b.ev(parks); out("parks",name,"load",k+1,raw,"after a resize",await b.ev(`(dispatchEvent(new Event('resize')),${parks})`));}
// where the hand of cards ends up, and how the finished recording is drawn, over many loads
const tally=async(what,w,h,make)=>{await b.size(w,h); const t={}; for(let k=0;k<(process.env.LOADS||12);k++) for(const [name,s] of Object.entries(sites)){const v=await make(s,k); ((t[name]??={})[v]??=0); t[name][v]++;} for(const n in t) out("tally",what,w,n,t[n]);};
for(const [w,h] of [[1440,900],[1024,768]]) await tally("fan as loaded",w,h,async(s,k)=>{await b.go(s.url+"?still-fan"+k); await b.sleep(900); return b.ev("document.getElementById('fan').style.transform||'no shift'");});
motion="reduce"; await media();
for(const [w,h] of [[390,844],[1024,768]]) await tally("recording picture",w,h,async(s,k)=>{await b.go(s.url+"?still-rec"+k); await b.ev("document.getElementById('voice-screen').scrollIntoView({behavior:'instant'})"); await ready(); const d=(await b.send("Page.captureScreenshot")).result.data; return createHash("sha1").update(d).digest("hex").slice(0,8);});
motion="no-preference"; await media();
for(const [w,h] of [[1440,900],[1024,768],[390,844]]) for(const [name,s] of Object.entries(sites)){
 const id=`${theme}-${w}-${name}`, say=(c,v)=>out(c,name.padEnd(6),theme,`${w}x${h}`,v); let n=0; const go=q=>b.go(s.url+"?"+(++n)+q);
 await b.size(w,h); await b.send("Input.dispatchMouseEvent",{type:"mouseMoved",x:2,y:h-2}); // the pointer off everything, not where the last round left it
 motion="reduce"; await media(); await go("");
 out("theme",name,await b.ev("document.documentElement.dataset.theme||'light'"));
 await b.ev("document.getElementById('voice-screen').scrollIntoView({behavior:'instant'})"); await ready(); await b.ev("document.getElementById('voice-screen').scrollIntoView({behavior:'instant'})"); await b.sleep(300); say("9b08b89 recorder, reduce motion",await b.ev(rec)); await shot("rec-"+id);
 await b.ev("scrollTo({top:0,behavior:'instant'})"); await b.sleep(300); await b.ev("document.querySelector('.fcard.r0').click()"); await b.sleep(400);
 say("58e1b5a bars, reduce motion",await b.ev(`(()=>{const i=document.querySelector('.is-speaking .orb-bars i');return i?getComputedStyle(i).animationName+' '+getComputedStyle(i).height:'not speaking'})()`)); await shot("bars-"+id);
 await go(""); await b.ev("document.querySelector('a[href=\"#get\"]').click()"); const ys=[]; for(let i=0;i<6;i++){ys.push(await b.ev("Math.round(scrollY)")); await b.sleep(60);} say("58e1b5a Download scroll, reduce motion",ys);
 motion="no-preference"; await media();
 await go(""); await b.ev("document.querySelector('.fcard.r0').click()"); await b.sleep(400); const an=await b.ev(`(()=>{const i=document.querySelector('.is-speaking .orb-bars i');return i?getComputedStyle(i).animationName:'not speaking'})()`); say("58e1b5a motion on: bars, scroll-behavior",[an,await b.ev("getComputedStyle(document.documentElement).scrollBehavior")]);
 await go(""); await b.ev(seek(0.1)); await b.sleep(500); await b.click(".tab.yt"); await b.sleep(1000); await b.click(".tab.rd"); await b.sleep(2300); say("a074880 YouTube then Reddit",await b.ev(st));
 for(const [p,btn] of [[0.35,"#back"],[0.35,"#allow"],[0.6,"#back"]]){await go(""); await ready(); await b.ev(seek(p)); await b.sleep(800); const was=await b.ev(st); await b.click(btn); await b.sleep(800); const r=await b.ev(st); say(`1fed6ef ${btn} at ${p}`,{was:[was.popup,was.title],now:[r.popup,r.front]}); if(p===0.35&&btn==="#back")await shot("back-"+id);}
 await b.ev("scrollBy({top:3,behavior:'instant'})"); await b.sleep(500); say("1fed6ef then scroll 3 px",await b.ev(st));
 await go(""); await b.ev(seek(0.9)); await b.sleep(900); await b.ev("document.querySelector('.tab.rd').focus()"); await b.key("Tab"); say("eee66fc Tab after Reddit at the report",await b.ev("document.activeElement.id||document.activeElement.className"));
 const fade=(from,to)=>`(async()=>{const f=document.getElementById('f-caught');const at=p=>{const e=document.getElementById('scene');scrollTo({top:e.offsetTop+(e.offsetHeight-innerHeight)*p,behavior:'instant'})};at(${from});await new Promise(r=>setTimeout(r,700));const seen=[];const t0=performance.now();at(${to});while(performance.now()-t0<320){await new Promise(requestAnimationFrame);const c=getComputedStyle(f);seen.push([Math.round(performance.now()-t0),c.visibility==='visible'?+(+c.opacity).toFixed(2):0]);}const near=ms=>seen.reduce((a,x)=>Math.abs(x[0]-ms)<Math.abs(a[0]-ms)?x:a);return [40,80,120,160,240].map(ms=>near(ms).join('ms:'))})()`;
 say("eee66fc how much of the reminder shows, leaving",await b.ev(fade(0.35,0.9))); say("eee66fc how much of the reminder shows, coming back",await b.ev(fade(0.9,0.35)));
 // at rest, motion on, clock and card rotation held so the two can be compared pixel by pixel
 await go("still"); await ready(); await shot("rest-top-"+id);
 for(const p of [0.1,0.35,0.6,0.9]){await b.ev(seek(p)); await b.sleep(1400); await shot(`rest-demo${p*100}-`+id);}
 await b.ev("document.getElementById('voice-screen').scrollIntoView({behavior:'instant'})"); await b.sleep(8600); await shot("rest-voice-"+id);
 await b.ev("scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'})"); await b.sleep(900); await shot("rest-end-"+id);
}
if(theme==="dark"&&!process.env.ENGINE) for(const w of [921,1100,1280,1440,1920,2560]) for(const [name,s] of Object.entries(sites)) {await b.size(w,900); const got=[]; for(let k=0;k<3;k++){await b.go(s.url+"?still"+k); await b.sleep(900); got.push(await b.ev(`JSON.stringify([document.getElementById('fan').style.transform||'no shift',...[...document.querySelectorAll('.fcard')].map(c=>{const r=c.getBoundingClientRect();return [r.left,r.top,r.right,r.bottom].map(x=>+x.toFixed(1)).join(',')})])`));} out("12907dc fan, script on time",name,w,got.every(x=>x===got[0])?got[0]:got);}
out("page errors",b.errs); await b.kill(); Object.values(sites).forEach(s=>s.close()); process.exit(b.errs.length?1:0);
