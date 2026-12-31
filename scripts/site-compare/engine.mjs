// The same few browser calls as cdp.mjs, for Safari's engine and Firefox through Playwright (installed by the workflow only).
import * as pw from "playwright";
export async function browser(engine){
  const own=await pw[engine].launch(engine==="firefox"?{firefoxUserPrefs:{"media.autoplay.default":0,"media.autoplay.blocking_policy":0}}:{});
  const page=await (await own.newContext()).newPage(), errs=[]; page.on("pageerror",e=>errs.push(String(e)));
  console.log(engine,own.version());
  const sleep=ms=>new Promise(d=>setTimeout(d,ms)), ev=e=>page.evaluate(e);
  const send=async(method,a={})=>{switch(method){
    case "Emulation.setEmulatedMedia": {const f=Object.fromEntries(a.features.map(x=>[x.name,x.value])); return page.emulateMedia({reducedMotion:f["prefers-reduced-motion"],colorScheme:f["prefers-color-scheme"]});}
    case "Page.addScriptToEvaluateOnNewDocument": return page.addInitScript(a.source);
    case "Page.captureScreenshot": return {result:{data:(await page.screenshot({animations:"allow",caret:"initial"})).toString("base64")}};
    case "Input.dispatchMouseEvent": return page.mouse.move(a.x,a.y);
    case "DOM.enable": case "CSS.enable": return;
    default: throw new Error("not here: "+method);}};
  const click=async sel=>{const b=await ev(`(()=>{const r=document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})()`); await page.mouse.click(b[0],b[1]);};
  return {send,ev,sleep,errs,click,go:u=>page.goto(u),size:(width,height)=>page.setViewportSize({width,height}),key:k=>page.keyboard.press(k),kill:()=>own.close()};
}
