// cmp.mjs THEME [AFTER]: before and after side by side in two frames of one page; every element's (and ::before/::after's) computed style and box compared, per state and size.
import {serve,browser} from "./cdp.mjs"; import fs from "node:fs";
const theme=process.argv[2], after=process.argv[3]; const root="cmp-"+process.pid; fs.rmSync(root,{recursive:true,force:true}); fs.mkdirSync(root);
fs.cpSync("before",root+"/before",{recursive:true}); fs.cpSync(after,root+"/after",{recursive:true});
fs.writeFileSync(root+"/index.html",`<!doctype html><style>body{margin:0;display:flex}iframe{border:0;flex:none}</style><iframe id=before></iframe><iframe id=after></iframe><script>
const F=["before","after"].map(i=>document.getElementById(i)), both=f=>F.map(x=>f(x.contentWindow,x.contentDocument));
async function load(w,h){await Promise.all(F.map(f=>new Promise(r=>{f.style.width=w+"px";f.style.height=h+"px";f.onload=r;f.src=f.id+"/?still"+Math.random();})));await Promise.all(both((W,D)=>D.fonts.ready));}
const settle=()=>both((W,D)=>{for(let k=0;k<3;k++)D.getAnimations().forEach(a=>{try{a.finish()}catch{a.cancel()}});});
const name=(e,D)=>{let s=e.tagName.toLowerCase()+(e.classList[0]?"."+e.classList[0]:"");for(let p=e.parentElement,n=0;p&&p!==D.body&&n<2;p=p.parentElement,n++)s=(p.classList[0]||p.tagName.toLowerCase())+">"+s;return s;};
function compare(){settle();both(W=>W.dispatchEvent(new W.Event("resize")));settle();const [A,B]=both((W,D)=>[...D.querySelectorAll("html,body,body *")].filter(e=>e.tagName!=="SCRIPT"));const out={},add=(k,v)=>{(out[k]??=[0,v])[0]++;};if(A.length!==B.length)return {count:[A.length,B.length]};
 const [WA,WB]=F.map(f=>f.contentWindow);let checked=0;
 A.forEach((a,i)=>{const b=B[i];if(a.tagName!==b.tagName)add("tag "+name(a,WA.document),[a.tagName,b.tagName]);const ra=a.getBoundingClientRect(),rb=b.getBoundingClientRect();for(const k of ["left","top","width","height"])if(Math.abs(ra[k]-rb[k])>0.01)add("BOX "+name(a,WA.document),[k,ra[k],rb[k]]);
  if((a.childElementCount?"":a.textContent)!==(b.childElementCount?"":b.textContent))add("TEXT "+name(a,WA.document),[a.textContent,b.textContent]);
  for(const ps of [null,"::before","::after"]){const ca=WA.getComputedStyle(a,ps),cb=WB.getComputedStyle(b,ps);if(ps&&ca.content==="none"&&cb.content==="none")continue;for(let j=0;j<ca.length;j++){const p=ca[j]; if(p.startsWith("--"))continue; /* a name for a value: what it does shows in the real properties */ const x=ca.getPropertyValue(p),y=cb.getPropertyValue(p);checked++;if(x!==y)add(name(a,WA.document)+(ps||"")+" "+p,[x,y]);}}});
 return {elements:A.length,checked,diff:out};}
const goto=p=>both((W,D)=>{const e=D.getElementById("scene");W.scrollTo({top:e.offsetTop+(e.offsetHeight-W.innerHeight)*p,behavior:"instant"});});
const add=(sel,...c)=>both((W,D)=>D.querySelectorAll(sel).forEach(e=>e.classList.add(...c)));
</script>`);
const s=await serve(root), dir=process.cwd()+"/prof-cmp-"+theme+Date.now(), b=await browser(dir,9500+Math.floor(Math.random()*400));
const all={}; let checked=0,states=0;
const note=async(what)=>{const r=await b.ev("compare()"); states++; if(r.count){all["ELEMENT COUNT"]=[1,r.count,what];return;} checked+=r.checked; for(const [k,[n,v]] of Object.entries(r.diff)){(all[k]??=[0,v,what])[0]+=n;}};
// Only Chrome and Edge can hold a pseudo-class; elsewhere the two copies' stylesheets take a class of the same weight for it.
if(process.env.ENGINE)for(const side of ["before","after"]){const f=root+"/"+side+"/styles.css"; fs.writeFileSync(f,fs.readFileSync(f,"utf8").replaceAll("@media (hover: hover)","@media all").replaceAll(":hover",".is-hover").replaceAll(":active",".is-active"));}
const force=async(sels,pseudo)=>{if(process.env.ENGINE)return void await b.ev(`(()=>{both((W,D)=>D.querySelectorAll(${JSON.stringify(sels)}).forEach(e=>{e.classList.toggle("is-hover",${pseudo.includes("hover")});e.classList.toggle("is-active",${pseudo.includes("active")});}));return 0})()`);
 await b.send("DOM.getDocument",{depth:0}); for(let f=0;f<2;f++){const n=await b.ev(`F[${f}].contentDocument.querySelectorAll(${JSON.stringify(sels)}).length`); for(let i=0;i<n;i++){const o=await b.send("Runtime.evaluate",{expression:`F[${f}].contentDocument.querySelectorAll(${JSON.stringify(sels)})[${i}]`}); const d=await b.send("DOM.requestNode",{objectId:o.result.result.objectId}); await b.send("CSS.forcePseudoState",{nodeId:d.result.nodeId,forcedPseudoClasses:pseudo});}}};
await b.send("DOM.enable"); await b.send("CSS.enable"); await b.send("Page.addScriptToEvaluateOnNewDocument",{source:"window.setInterval=()=>0;let n=7;Math.random=()=>(n=(n*9301+49297)%233280)/233280;"}); await b.size(3000,1000); await b.go(s.url);
const press=".btn,.tab,.vrow,.vcard,.tile,.fcard,.eye,button.orb";
const run=async(w,h,motion,full)=>{const at=`${w}x${h}${motion==="reduce"?" reduce":""} `;
 await b.send("Emulation.setEmulatedMedia",{features:[{name:"prefers-reduced-motion",value:motion},{name:"prefers-color-scheme",value:theme}]});
 await b.ev(`load(${w},${h})`); await b.sleep(250); await note(at+"top");
 if(full){await force(press,["hover"]); await note(at+"hover"); await force(press,["hover","active"]); await note(at+"press"); await force(press,[]);}
 await b.ev("void goto(0.35)"); await b.sleep(120); await b.ev(`void 0;add(".fcard,.vrow,.voice","is-speaking");add(".deal","in");add(".recbox","live");add(".fcard .w:first-child,.vrow .w:first-child","on")`); await note(at+"reminder, all speaking, recording");
 if(full){await force(press,["hover","active"]); await note(at+"press while speaking"); await force(press,[]);}
 await b.ev("void goto(0.6)"); await b.sleep(120); await b.ev(`both((W,D)=>{D.getElementById("recbox").className="pane recbox building";D.querySelector('[data-os=mac]').click();})`); await note(at+"phone, building, mac");
 await b.ev("void goto(0.9)"); await b.sleep(150); await b.ev(`both((W,D)=>{D.getElementById("recbox").className="pane recbox ready";D.querySelector('[data-os=win]').click();});add(".deal","covered");add(".eye","wink");add("header","tagged")`); await note(at+"report, ready, windows, covered");
 if(full){await force(press,["hover"]); await note(at+"hover at the report"); await force(press,[]);}
};
for(const a of process.argv.slice(4)){const [d,m]=a.split(":"),[w,h]=d.split("x").map(Number); await run(w,h,m==="r"?"reduce":"no-preference",m!=="n");}
console.log(theme,after,"states",states,"values compared",checked);
for(const [k,v] of Object.entries(all).sort()) console.log(v[0]+"x",k,"|",JSON.stringify(v[1]).slice(0,260),"| first at",v[2]);
const wrong=Object.keys(all).filter(k=>!/wave>i transition-(property|duration|delay|timing-function|behavior)$/.test(k)); console.log(wrong.length?"DIFFERENT in "+wrong.length:"SAME, apart from the bars' unused transition","page errors",b.errs); await b.kill(); s.close(); fs.rmSync(root,{recursive:true,force:true}); process.exit(wrong.length||b.errs.length||!states?1:0);
