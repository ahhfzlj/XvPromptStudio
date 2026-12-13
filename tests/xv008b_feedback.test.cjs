'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs/promises');

const path = require('node:path');
const {test} = require('node:test');
const {setTimeout:pause} = require('node:timers/promises');

const root = path.resolve(__dirname,'..');
const proof = process.env.XV008B_PROOF || path.join(root,'build','.proof');
const edge = process.env.XV_EDGE || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';

async function until(probe,description,timeout=6500) {
  const end=Date.now()+timeout;
  do {
    const value=await probe();
    if (value) return value;
    await pause(25);
  } while (Date.now()<end);
  throw new Error('Timed out: '+description);
}

async function connect(profile) {
  const port=await until(async ()=>{
    try {return (await fs.readFile(path.join(profile,'DevToolsActivePort'),'utf8')).split(/\r?\n/)[0];}
    catch {return '';}
  },'Edge debugging port');
  const pages=await fetch('http://127.0.0.1:'+port+'/json/list').then(response=>response.json());
  const ws=new WebSocket(pages.find(page=>page.type==='page').webSocketDebuggerUrl);
  await once(ws,'open',{signal:AbortSignal.timeout(5000)});
  let id=0;
  const pending=new Map(), events=new Map();
  ws.addEventListener('message',({data})=>{
    const msg=JSON.parse(data);
    if (msg.method) events.get(msg.method)?.(msg.params);
    const item=pending.get(msg.id);
    if (!item) return;
    pending.delete(msg.id);
    clearTimeout(item.timer);
    if (msg.error) item.reject(new Error(JSON.stringify(msg.error)));
    else item.resolve(msg.result);
  });
  const send=(method,params={})=>new Promise((resolve,reject)=>{
    const request=++id;
    const timer=setTimeout(()=>{pending.delete(request);reject(new Error(method+' timed out'));},10000);
    pending.set(request,{timer,resolve,reject});
    ws.send(JSON.stringify({id:request,method,params}));
  });
  const run=async (fn,...args)=>{
    const {result,exceptionDetails}=await send('Runtime.evaluate',{
      expression:'('+fn.toString()+')(...'+JSON.stringify(args)+')',awaitPromise:true,returnByValue:true});
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  };
  return {send,run,on:(name,handler)=>events.set(name,handler),close:()=>ws.close()};
}


test('XV-008B references, feedback, cancellation and private preferences', {timeout:65000}, async()=>{
  await fs.mkdir(proof,{recursive:true});
  const folder=await fs.mkdtemp(path.join(proof,'xv008b-edge-'));
  const profile=path.join(folder,'profile');
  const fixture=spawn(path.join(root,'.venv','Scripts','python.exe'),
    ['-B','tests/fixture_ui.py','--dispatch-fixture','--data-dir',path.join(folder,'隔离 数据')],{cwd:root,windowsHide:true,stdio:['ignore','pipe','pipe']});
  let stdout='',browser,client;
  const errors=[],external=[],shots=[];
  fixture.stdout.on('data',part=>stdout+=part);
  try {
    const url=await until(()=>stdout.trim().match(/^http:\/\/127\.0\.0\.1:\d+\/app\/[^/]+\/$/m)?.[0],'synthetic server');
    await fs.mkdir(profile);
    browser=spawn(edge,['--headless=new','--disable-gpu','--disable-background-networking','--disable-component-update',
      '--no-first-run','--disable-extensions','--disable-sync','--no-proxy-server',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
      '--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{windowsHide:true,stdio:'ignore'});
    client=await connect(profile);
    const {send,run,on}=client;
    on('Runtime.exceptionThrown',info=>errors.push(info.exceptionDetails.text));
    on('Network.requestWillBeSent',({request})=>{
      if (/^https?:/.test(request.url)&&!request.url.startsWith(new URL(url).origin+'/')) external.push(request.url);
    });
    for (const domain of ['Page','Runtime','Network']) await send(domain+'.enable');
    const width=(px)=>send('Emulation.setDeviceMetricsOverride',{width:px,height:960,deviceScaleFactor:1,mobile:false});
    const click=selector=>run(s=>document.querySelector(s).click(),selector);
    const read=selector=>run(s=>document.querySelector(s)?.textContent || '',selector);
    const waitForText=(selector,value)=>until(async ()=>(await read(selector)).includes(value),value);
    const capture=async(name,selector)=>{
      if (selector) await run(s=>{
        const top=document.querySelector(s).getBoundingClientRect().top+scrollY;
        const header=document.querySelector('header').getBoundingClientRect().height;
        window.scrollTo({top:Math.max(0,top-header-24),behavior:'instant'});
      },selector);
      await pause(350);
      const screenshot=(await send('Page.captureScreenshot',{format:'png'})).data;
      const file='xv008b-'+name+'.png';
      await fs.writeFile(path.join(proof,file),Buffer.from(screenshot,'base64'));
      shots.push(file);
    };
    await width(1280);
    await send('Page.navigate',{url:url});
    await until(()=>run(()=>window.xvReady),'Xv ready');
    const old=await fs.readFile(path.join(root,'build','.proof','xv007-baseline','web','index.html'),'utf8');
    const ids=Array.from(old.matchAll(/\bid="([^"]+)"/g),row=>row[1]);
    assert.equal(ids.length,73);
    assert.deepEqual(await run(keys=>keys.filter(id=>!document.getElementById(id)),ids),[]);
    assert.equal(await run(()=>document.querySelectorAll('#navigation [data-view]').length),4);
    await run(async()=>{
      const token=document.querySelector('meta[name=xv-token]').content;
      const response=await fetch('/api/settings',{method:'POST',headers:{'X-Xv-Token':token,'Content-Type':'application/json'},
        body:JSON.stringify({provider:'codex',enabled:true,model:''})});
      if (!response.ok) throw Error(await response.text());
      const field=document.querySelector('#requirement');
      field.value='画窗边的茶杯，保留左侧留白。';
      field.dispatchEvent(new Event('input',{bubbles:true}));
      const target=document.querySelector('#tool');
      target.value='google_flow';
      target.dispatchEvent(new Event('change',{bubbles:true}));
    });
    await run(()=>loadSettings());
    const upload=async kind=>{
      await run(which=>{
        const canvas=document.createElement('canvas');
        canvas.width=96;
        canvas.height=72;
        const brush=canvas.getContext('2d');
        brush.fillStyle='#c8584d';
        brush.fillRect(20,20,56,40);
        const bytes=Uint8Array.from(atob(canvas.toDataURL().split(',')[1]),char=>char.charCodeAt(0));
        const input=document.querySelector('#'+which+'-images');
        const transfer=new DataTransfer();
        transfer.items.add(new File([bytes],'合成茶杯.png',{type:'image/png'}));
        input.files=transfer.files;
        input.dispatchEvent(new Event('change',{bubbles:true}));
      },kind);
      await waitForText('#'+kind+'-list','合成茶杯.png');
    };
    const fill=(selector,value)=>run((s,v)=>{
      const input=document.querySelector(s);
      input.value=v;
      input.dispatchEvent(new Event('input',{bubbles:true}));
    },selector,value);
    const prefs=()=>run(()=>api('preferences'));
    const history=()=>run(async()=>(await api('library?kind=history')).items.length);
    await upload('reference');
    await fill('#reference-list input[type=text]','杯型与图案');
    await capture('reference-1280','#compose-form');
    await click('#generate');
    await waitForText('#generation-state','已优化并保存');
    await waitForText('#visual-result','杯型与图案');
    assert.equal(await history(),1);
    await click('#feedback-panel summary');
    await upload('generated');
    await fill('#feedback-input','慢请求，保留窗景');
    await click('#feedback-submit');
    await waitForText('#feedback-status','正在诊断');
    await pause(400);
    await click('#feedback-cancel');
    await waitForText('#feedback-status','已取消');
    await pause(450);
    assert.equal(await history(),1);
    await fill('#feedback-input','降低杯面高光，保留窗景和构图。');
    await capture('feedback-input','#feedback-panel');
    await click('#feedback-submit');
    await waitForText('#optimizer-result h2','局部修改指令');
    assert.equal(await history(),2);
    assert.equal((await prefs()).items.length,0);
    await waitForText('#compiled-prompt','保留窗景');
    for (const name of ['提示词问题','参考图与分工','模型与平台限制','动作与结构','审美偏差','完整修订提示词']) {
      await waitForText('#visual-result',name);
    }
    await capture('diagnosis-1280','#optimizer-result');
    await width(720);
    await capture('diagnosis-720','#optimizer-result');
    assert.equal(await run(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await click('#visual-result .actions button');
    await waitForText('#visual-result','已记住');
    assert.equal((await prefs()).items.length,1);
    await click('#learning-details-toggle');
    await waitForText('#learning-content','模型可发现');
    await waitForText('#learning-content','工具调用');
    await click('#navigation [data-view=kb]');
    await click('[data-kb-view=preferences]');
    await waitForText('#preference-list','避免塑料高光');
    await click('#preference-list button');
    await fill('#pref-title','静物材质');
    await fill('#pref-scope','陶器');
    await click('#dialog-content .primary');
    await waitForText('#preference-list','静物材质');
    await click('#preference-list input');
    await until(async()=>!(await prefs()).items[0].enabled,'individual toggle');
    await click('#preferences-enabled');
    await until(async()=>!(await prefs()).enabled,'master toggle');
    await capture('preferences-720','#preferences-view');
    assert.equal(await run(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await click('#preference-list button.quiet');
    assert.equal((await prefs()).items.length,1);
    await click('#dialog-content .destructive');
    await until(async()=>!(await prefs()).items.length,'isolated deletion');
    await click('#preference-add');
    await fill('#pref-title','光影');
    await fill('#pref-description','使用柔和侧光');
    await click('#dialog-content .primary');
    await waitForText('#preference-list','使用柔和侧光');
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    await fs.writeFile(path.join(proof,'xv008b-edge-checks.json'),JSON.stringify({
      shots,errors,external,preservedStaticIds:ids.length,navigation:4,viewport:720,
      historyAfterCancel:1,historyAfterFeedback:2,preferenceCrud:true},null,2));
  } finally {
    client?.close();
    for (const child of [browser,fixture]) if (child && child.exitCode===null) {
      const ended=once(child,'exit',{signal:AbortSignal.timeout(6000)});
      child.kill();
      await ended.catch(()=>{});
    }
    const rel=path.relative(proof,folder);
    assert.ok(rel.startsWith('xv008b-edge-')&&!rel.includes(path.sep));
    await fs.rm(folder,{recursive:true,force:true,maxRetries:5,retryDelay:150});
  }
});
