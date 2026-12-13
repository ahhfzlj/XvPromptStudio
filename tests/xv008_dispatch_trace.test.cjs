'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs/promises');

const path = require('node:path');
const {test} = require('node:test');
const {setTimeout:pause} = require('node:timers/promises');

const root = path.resolve(__dirname,'..');
const proof = process.env.XV008_DISPATCH_PROOF || path.join(root,'build','.proof');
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


test('XV-008-Dispatch shows seven factual Skill stages in Edge', {timeout:45000}, async()=>{
  await fs.mkdir(proof,{recursive:true});
  const folder=await fs.mkdtemp(path.join(proof,'xv008-dispatch-edge-'));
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
      const file='xv008-dispatch-'+name+'.png';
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
      field.value='芙宁娜靠在深夜车窗旁，左边给应用快捷方式留出空间，画面里有孤独感。';
      field.dispatchEvent(new Event('input',{bubbles:true}));
      const target=document.querySelector('#tool');
      target.value='google_flow';
      target.dispatchEvent(new Event('change',{bubbles:true}));
    });
    await waitForText('.skill-preview','已启用');
    await waitForText('#skill-preview-list','已启用 4 项');
    await waitForText('#skill-preview-list','按语义自主发现');
    assert.equal(await run(()=>document.querySelectorAll('#skill-preview-list .tag').length),0);
    await capture('enabled-skills');
    await click('#include-strategy');
    await click('#generate');
    await waitForText('#generation-state','已优化并保存');
    assert.equal(await run(()=>document.querySelector('#learning-details').open),false);
    await click('#learning-details-toggle');
    for (const text of ['已安装','已启用','知识库检索与读取','模型可发现','实际激活',
                        '工具调用','Skill 指令','参考文件']) await waitForText('#learning-content',text);
    await run(()=>Array.from(document.querySelectorAll('.optimization-detail details summary'))
      .find(node=>node.textContent==='未选中与排除说明').click());
    await waitForText('#learning-content','wallpaper-composition · 插画目的没有屏幕裁切要求');
    await waitForText('#learning-content','fixture-palette · 工具调用 · 请求读取');
    await waitForText('#learning-content','实际读取');
    await waitForText('#learning-content','anti-ai-slop.md');
    await waitForText('#learning-content','图标位置待确认');
    await waitForText('#learning-content','模型声明采用');
    await waitForText('#learning-content','原生会话 1 次');
    await run(()=>Array.from(document.querySelectorAll('.optimization-detail details summary'))
      .find(node=>node.textContent==='调用链与 Token').click());
    await waitForText('#learning-content','Agent 优化');
    await waitForText('#learning-content','未通过校验');
    await waitForText('#learning-content','fake-id');
    await waitForText('#learning-content','完整送入上下文');
    await waitForText('#learning-content','成品引文');
    await waitForText('#learning-content','read_knowledge');
    await waitForText('#learning-content','上下文分项估算 Token');
    await until(()=>run(()=>!document.querySelector('#learning-content').classList.contains('is-folding')),'learning expansion settled');
    await capture('trace-1280','.optimization-detail');
    await width(720);
    await capture('trace-720','.optimization-detail');
    await capture('evidence-720','.optimization-detail > div:last-of-type');
    assert.equal(await run(()=>document.documentElement.scrollWidth<=innerWidth),true);
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    await fs.writeFile(path.join(proof,'xv008-dispatch-edge-checks.json'),JSON.stringify({shots,errors,external,preservedStaticIds:ids.length,
      navigation:4,viewport:720,decodedTrace:['已安装','已启用','已启用','模型可发现','选择与排除','完整指令','参考文件']},null,2)+'\n');
  } finally {
    if (client) await client.send("Browser.close").catch(()=>{});
    client?.close();
    for (const child of [browser,fixture]) if (child && child.exitCode===null) {
      const ended=once(child,'exit',{signal:AbortSignal.timeout(6000)});
      child.kill();
      await ended.catch(()=>{});
    }
    const rel=path.relative(proof,folder);
    assert.ok(rel.startsWith('xv008-dispatch-edge-')&&!rel.includes(path.sep));
    await fs.rm(folder,{recursive:true,force:true,maxRetries:5,retryDelay:150});
  }
});
