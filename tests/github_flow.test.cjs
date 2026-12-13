'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs/promises');

const path = require('node:path');
const {test} = require('node:test');
const {setTimeout:pause} = require('node:timers/promises');

const root = path.resolve(__dirname,'..');
const proof = process.env.GITHUB_UI_PROOF || path.join(root,'build','.proof');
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


test('GitHub: choose repository and skill, review, disable, reload and update', {timeout:60000}, async()=>{
  await fs.mkdir(proof,{recursive:true});
  const folder=await fs.mkdtemp(path.join(proof,'github-edge-'));
  const profile=path.join(folder,'profile');
  const fixture=spawn(path.join(root,'.venv','Scripts','python.exe'),
    ['-B','tests/github_fixture.py','--data-dir',path.join(folder,'test data')],
    {cwd:root,windowsHide:true,stdio:['ignore','pipe','pipe']});
  let stdout='', browser, client;
  fixture.stdout.on('data',chunk=>stdout+=chunk);
  fixture.stderr.on('data',chunk=>process.stderr.write(chunk));
  try {
    const app=await until(()=>stdout.trim().match(/^http:\/\/127\.0\.0\.1:\d+\/app\/[^/]+\/$/m)?.[0],
      'local GitHub fixture');
    await fs.mkdir(profile);
    browser=spawn(edge,['--headless=new','--disable-gpu','--disable-background-networking',
      '--disable-component-update','--no-first-run','--disable-extensions','--disable-sync','--no-proxy-server',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
      '--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],
      {windowsHide:true,stdio:'ignore'});
    client=await connect(profile);
    const {send,run}=client;
    const click=selector=>until(()=>run(s=>{
      const element=document.querySelector(s);
      if (!element?.getClientRects().length || element.disabled) return false;
      element.click();
      return true;
    },selector),selector);
    const button=(text,inList=false)=>until(()=>run((label,list)=>{
      const scope=list ? [...document.querySelectorAll('#skills-list .skill-row')]
          .find(row=>row.textContent.includes('github-ui-example')) : document.querySelector('dialog[open]');
      const el=scope && [...scope.querySelectorAll('button')].find(b=>
          b.getClientRects().length && !b.disabled && b.textContent.includes(label));
      if (!el) return false;
      el.click();
      return true;
    },text,inList),text);
    const state=()=>run(()=>[...document.querySelectorAll('#skills-list .skill-row')]
      .filter(row=>row.textContent.includes('github-ui-example'))
      .map(row=>[row.textContent.includes('Fixture revision 2') ? 2 :
                 row.textContent.includes('Fixture revision 1') ? 1 : 0,
                 row.querySelector('input[type=checkbox]').checked]));
    const openSkills=async()=>{
      await until(()=>run(()=>window.xvReady),'Xv ready');
      await click('[data-view=kb]');
      await click('[data-kb-view=skills]');
      await until(()=>run(()=>document.querySelector('#skills-list .skill-row')!==null),'list');
    };
    await send('Page.navigate',{url:app});
    await openSkills();
    await click('#import-skill-github');
    await until(()=>run(()=>{
      const q=document.querySelector('#github-query');
      if (!q) return false;
      q.value='repo';
      q.dispatchEvent(new Event('input',{bubbles:true}));
      return true;
    }),'search field');
    await button('查找项目');
    await button('owner/repo');
    await button('skills/example/SKILL.md');
    assert.deepEqual(await state(),[]);
    await button('确认导入');
    await until(async()=>(await state())[0]?.[0]===1,'first install');
    assert.deepEqual(await state(),[[1,true]]);
    await run(()=>[...document.querySelectorAll('#skills-list .skill-row')]
      .find(row=>row.textContent.includes('github-ui-example')).querySelector('input[type=checkbox]').click());
    await until(()=>run(()=>[...document.querySelectorAll('#skills-list .skill-row')]
      .some(row=>row.textContent.includes('github-ui-example') && row.textContent.includes('已停用'))),'disabled');
    await pause(500); // Let the debounced local preview finish before unloading.
    await send('Page.navigate',{url:'about:blank'});
    await until(()=>run(()=>location.href==='about:blank'),'unload');
    await send('Page.navigate',{url:app});
    await openSkills();
    assert.deepEqual(await state(),[[1,false]]);
    await button('检查更新',true);
    await until(()=>run(()=>document.querySelector('dialog[open]')?.textContent.includes('确认更新')),'review');
    assert.deepEqual(await state(),[[1,false]]);
    await button('确认更新');
    await until(async()=>(await state())[0]?.[0]===2,'updated');
    assert.deepEqual(await state(),[[2,false]]);
    await button('检查更新',true);
    await until(()=>run(()=>document.querySelector('dialog[open]')?.textContent.includes('文件没有变化')),'no changes');
    assert.deepEqual(await state(),[[2,false]]);
    console.log('Verified initial import, disabled state, reload, update and no changes');
  } catch (error) {
    if (client) console.error(await client.run(()=>document.querySelector('dialog[open]')?.innerText).catch(()=>null));
    console.error(error.message);
    throw error;
  } finally {
    if (client) {
      await pause(500);
      await client.send('Browser.close').catch(()=>{});
      await pause(700);
    }
    client?.close();
    for (const child of [browser,fixture]) {
      if (child && child.exitCode===null) {
        const ended=once(child,'exit',{signal:AbortSignal.timeout(6000)});
        child.kill();
        await ended.catch(()=>{});
      }
    }
    const relative=path.relative(proof,folder);
    assert.ok(relative.startsWith('github-edge-')&&!relative.includes(path.sep));
    await fs.rm(folder,{recursive:true,force:true,maxRetries:0}).catch(e=>console.warn('Temporary Edge profile still locked:',e.code));
  }
});
