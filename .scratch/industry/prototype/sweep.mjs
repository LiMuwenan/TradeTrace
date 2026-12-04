const PORT=9333, URL='file:///F:/Project/TradeTrace/.scratch/industry/prototype/temperature.html'
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms))
const v=await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json()
const ws=new WebSocket(v.webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r)
let seq=0; const pend=new Map()
ws.onmessage=(m)=>{const d=JSON.parse(m.data); if(d.id&&pend.has(d.id)){pend.get(d.id)(d.result);pend.delete(d.id)}}
const send=(method,params={},sessionId)=>{seq++;ws.send(JSON.stringify({id:seq,method,params,...(sessionId?{sessionId}:{})}));return new Promise(r=>pend.set(seq,r))}
const {targetId}=await send('Target.createTarget',{url:'about:blank'})
const {sessionId}=await send('Target.attachToTarget',{targetId,flatten:true})
await send('Page.enable',{},sessionId)
const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:`(()=>{${e}})()`,returnByValue:true},sessionId);return r.result.value}
const out=[]
for (const [w,h] of [[1920,1080],[1600,1000],[1440,900],[1366,768],[1280,800]]) {
  await send('Emulation.setDeviceMetricsOverride',{width:w,height:h,deviceScaleFactor:1,mobile:false},sessionId)
  await send('Page.navigate',{url:URL},sessionId); await sleep(500)
  out.push(await ev(`
    const sc=document.querySelector('.table-scroll');
    const g=document.querySelector('.c-pad').getBoundingClientRect();
    return {vp:'${w}x${h}', rows:document.querySelectorAll('tbody tr.row').length,
      innerScroll: sc.scrollHeight-sc.clientHeight,
      pageScroll: document.documentElement.scrollHeight-innerHeight,
      gutter: Math.round(g.width),
      legendFits: (()=>{const el=document.querySelector('.c-pad .th-inner'); return el.scrollWidth<=el.clientWidth})(),
      xOverflow: document.documentElement.scrollWidth-innerWidth};
  `))
}
console.log(JSON.stringify(out,null,2)); ws.close()
