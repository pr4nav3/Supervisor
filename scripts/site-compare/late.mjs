// late.mjs: does the page end up where a resize would put it, whenever the font arrives? And when is the hand of cards measured?
import {serve,serving,browser} from "./cdp.mjs";
const b=await browser(process.cwd()+"/prof-late-"+Date.now(),9500+Math.floor(Math.random()*400));
const sites={before:await serve("before"),after:await serve("after"),late:await serve("late"),fan:await serve("fan")}; let n=0,bad=0;
// every load asks for a font it hasn't seen, as a first visit does: Firefox and Safari keep the last one otherwise
serving.edit={"index.html":t=>t.replaceAll("inter-variable.woff2","inter-variable.woff2?"+n).replaceAll('"styles.css"',`"styles.css?${n}"`),"styles.css":t=>t.replaceAll("inter-variable.woff2","inter-variable.woff2?"+n)};
const parks=`JSON.stringify([...document.querySelectorAll('.deal')].map(e=>parseFloat(e.style.getPropertyValue('--top'))).concat(parseFloat(document.querySelector('footer').style.marginBottom)))`;
await b.send("Page.addScriptToEvaluateOnNewDocument",{source:"window.setInterval=()=>0;"});
for(const [w,h] of [[1440,900],[1024,768]]) for(const wait of [0,1200]) for(const [name,s] of Object.entries(sites).slice(0,3)){
 await b.size(w,h); serving.wait={".woff2":wait}; const t={};
 for(let k=0;k<(wait?3:10);k++){await b.go(s.url+"?"+(++n)); await b.sleep(wait+900); const is=await b.ev(parks), should=await b.ev(`(dispatchEvent(new Event('resize')),${parks})`); const v=is===should?"where a resize puts them":`${is} but a resize gives ${should}`; t[v]=(t[v]||0)+1;}
 const wrong=Object.keys(t).some(v=>v.includes("but")); console.log("cards",`${w}x${h}`,"font held",wait,"ms",name,JSON.stringify(t));
 if(name==="late"&&wrong){bad++; console.log("WRONG: the fix leaves them off");} if(name!=="late"&&wait&&w===1440&&!wrong){bad++; console.log("WRONG: the check doesn't catch the old page");}
}
// the hand at 1024 ("fan" has the waiting change to how the hand is measured): every measurement it takes, and whether the last card ends inside the window
serving.edit["site.js"]=t=>{const at="    if (right > edge) fanBox"; if(!t.includes(at))throw new Error("fitFan has changed"); return t.replace(at,"    (window.FITS=window.FITS||[]).push(Math.round(performance.now())+'ms font '+document.fonts.status+' right '+Math.round(right)+' of '+edge+', last card '+(fcards[3].getAnimations?fcards[3].getAnimations().map(function(a){return a.transitionProperty+' '+Math.round(a.currentTime)}).join():'?'));\n"+at);};
await b.size(1024,768);
for(const [font,js] of [[0,0],[300,0],[1200,0],[0,400]]) for(const name of ["after","late","fan"]){ serving.wait={".woff2":font,"site.js":js}; let cut=0; const seen=[];
 for(let k=0;k<10;k++){await b.go(sites[name].url+"?"+(++n)); await b.sleep(font+1100); const r=await b.ev(`JSON.stringify([Math.round(Math.max(...[...document.querySelectorAll('.fcard')].map(c=>c.getBoundingClientRect().right))),document.documentElement.clientWidth,FITS])`); const [right,edge,fits]=JSON.parse(r); if(right>edge)cut++; seen.push((right>edge?"CUT ":"in  ")+right+"/"+edge+" "+fits.join(" | "));}
 console.log("hand 1024x768 font held",font,"site.js held",js,name,"cut off in",cut,"of 10"); for(const x of [...new Set(seen)].slice(0,5))console.log("   ",x);
}
console.log(bad?"WRONG in "+bad:"the late font is caught before and right after","page errors",b.errs); await b.kill(); process.exit(bad||b.errs.length?1:0);
