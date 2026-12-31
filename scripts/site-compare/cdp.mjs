import {spawn} from "node:child_process"; import http from "node:http"; import fs from "node:fs"; import path from "node:path";
const exe=process.env.BROWSER;
const types={".html":"text/html",".js":"text/javascript",".css":"text/css",".svg":"image/svg+xml",".woff2":"font/woff2",".mp3":"audio/mpeg",".png":"image/png"};
// what a test may hold back (by file ending, in ms) or change on the way
export const serving={wait:{},edit:{}};
export async function serve(root){const s=http.createServer((q,r)=>{let p=path.join(root,decodeURIComponent(q.url.split("?")[0])); if(p.endsWith("\\")||p.endsWith("/"))p+="index.html"; fs.readFile(p,async(e,b)=>{for(const [end,ms] of Object.entries(serving.wait))if(p.endsWith(end))await new Promise(d=>setTimeout(d,ms)); for(const [end,f] of Object.entries(serving.edit))if(!e&&p.endsWith(end))b=f(b.toString()); if(e){r.writeHead(404);r.end();return;} r.writeHead(200,{"content-type":types[path.extname(p)]||"application/octet-stream","cache-control":"no-store"});r.end(b);});}); await new Promise(d=>s.listen(0,"127.0.0.1",d)); return {url:"http://127.0.0.1:"+s.address().port+"/",close:()=>s.close()};}
export async function browser(dir,port,extra=[]){
  if(process.env.ENGINE)return (await import("./engine.mjs")).browser(process.env.ENGINE);
  const p=spawn(exe,["--headless=new","--disable-gpu","--no-sandbox","--disable-dev-shm-usage","--remote-debugging-port="+port,"--user-data-dir="+dir,"--no-first-run","--mute-audio","--autoplay-policy=no-user-gesture-required",...extra,"about:blank"],{stdio:"ignore"});
  let list; for(let i=0;i<160;i++){try{list=await (await fetch(`http://127.0.0.1:${port}/json`)).json(); if(list.find(t=>t.type==="page"))break;}catch{} await new Promise(d=>setTimeout(d,250));}
  const ws=new WebSocket(list.find(t=>t.type==="page").webSocketDebuggerUrl); await new Promise(d=>ws.onopen=d);
  let id=0; const wait=new Map(), errs=[]; ws.onmessage=m=>{const d=JSON.parse(m.data); if(d.id){wait.get(d.id)(d);wait.delete(d.id);} else if(d.method==="Runtime.exceptionThrown")errs.push(d.params.exceptionDetails.exception?.description||d.params.exceptionDetails.text);};
  const send=(method,params={})=>new Promise(r=>{wait.set(++id,r);ws.send(JSON.stringify({id,method,params}));});
  await send("Page.enable"); await send("Runtime.enable");
  const ev=async e=>{const r=await send("Runtime.evaluate",{expression:e,awaitPromise:true,returnByValue:true}); if(r.result.exceptionDetails)throw new Error(JSON.stringify(r.result.exceptionDetails)); return r.result.result.value;};
  const sleep=ms=>new Promise(d=>setTimeout(d,ms));
  const go=async u=>{await send("Page.navigate",{url:u}); for(let i=0;i<100;i++){await sleep(50); if(await ev("document.readyState==='complete'&&location.href!=='about:blank'"))break;}};
  const size=(w,h)=>send("Emulation.setDeviceMetricsOverride",{width:w,height:h,deviceScaleFactor:1,mobile:false});
  const click=async sel=>{const b=await ev(`(()=>{const r=document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})()`); for(const type of ["mousePressed","mouseReleased"])await send("Input.dispatchMouseEvent",{type,x:b[0],y:b[1],button:"left",clickCount:1});};
  const key=async k=>{const m={Tab:[9,"Tab"],Enter:[13,"Enter","\r"],Space:[32," "," "]}[k]; await send("Input.dispatchKeyEvent",{type:"keyDown",key:m[1],code:k,windowsVirtualKeyCode:m[0],text:m[2]}); await send("Input.dispatchKeyEvent",{type:"keyUp",key:m[1],code:k,windowsVirtualKeyCode:m[0]});};
  return {send,ev,go,size,click,key,sleep,errs,kill:async()=>{send("Browser.close"); await Promise.race([new Promise(d=>p.once("exit",d)),sleep(5000)]); p.kill();}};
}
