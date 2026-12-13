
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs/promises');
const path = require('node:path');
const {test} = require('node:test');
const {setTimeout: pause} = require('node:timers/promises');

const root=path.resolve(__dirname,'..');
const proof=path.join(root,'build','.proof');
const edge=process.env.XV_EDGE || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';

async function until(check,label,timeout=7000) {
  const end=Date.now()+timeout;
  do {
    const value=await check();
    if (value) return value;
    await pause(40);
  } while (Date.now()<end);
  throw new Error('Timed out: '+label);
}

async function connect(profile) {
  const port=await until(async ()=>{
    try { return (await fs.readFile(path.join(profile,'DevToolsActivePort'),'utf8')).split(/\r?\n/)[0]; }
    catch { return ''; }
  },'Edge debugging port');
  const pages=await fetch('http://127.0.0.1:'+port+'/json/list').then(r=>r.json());
  const ws=new WebSocket(pages.find(page=>page.type==='page').webSocketDebuggerUrl);
  await once(ws,'open',{signal:AbortSignal.timeout(5000)});
  let sequence=0;
  const pending=new Map(), handles=new Map();
  ws.addEventListener('message',({data})=>{
    const msg=JSON.parse(data);
    if (msg.method) handles.get(msg.method)?.(msg.params);
    const task=pending.get(msg.id);
    if (task) {
      pending.delete(msg.id);
      clearTimeout(task.timer);
      if (msg.error) task.reject(new Error(JSON.stringify(msg.error)));
      else task.resolve(msg.result);
    }
  });
  const send=(method,params={})=>new Promise((resolve,reject)=>{
    const id=++sequence;
    const timer=setTimeout(()=>{pending.delete(id);reject(new Error(method+' timed out'));},10000);
    pending.set(id,{timer,resolve,reject});
    ws.send(JSON.stringify({id,method,params}));
  });
  const run=async (fn,...args)=>{
    const {result,exceptionDetails}=await send('Runtime.evaluate',{
      expression:'('+fn.toString()+')(...'+JSON.stringify(args)+')',awaitPromise:true,returnByValue:true});
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  };
  return {send,run,on:(type,handler)=>handles.set(type,handler),close:()=>ws.close()};
}

async function stop(process) {
  if (!process || process.exitCode!==null || process.killed) return;
  const stopped=once(process,'exit',{signal:AbortSignal.timeout(4500)});
  process.kill();
  await stopped;
}

test('XV-005 motion and learning details in Edge',{timeout:110000},async suite=>{
  await fs.mkdir(proof,{recursive:true});
  const dir=await fs.mkdtemp(path.join(proof,'xv005-edge-'));
  const profile=path.join(dir,'edge');
  await fs.mkdir(profile);
  const errors=[], external=[], posts=[], widths=[];
  let server,browser,client;
  try {
    let boot='';
    server=spawn(path.join(root,'.venv','Scripts','python.exe'),
      ['-B','tests/fixture_ui.py','--data-dir',path.join(dir,'fixture data')],
      {cwd:root,windowsHide:true,stdio:['ignore','pipe','ignore']});
    server.stdout.on('data',chunk=>{boot+=chunk.toString('utf8');});
    const address=await until(()=>/^http:\/\/127\.0\.0\.1:\d+\/app\/[A-Za-z0-9_-]+\/$/m.exec(boot)?.[0],'fixture URL');
    const origin=new URL(address).origin;
    browser=spawn(edge,['--headless=new','--disable-gpu','--disable-background-networking','--disable-component-update',
      '--no-first-run','--disable-extensions','--disable-sync','--no-proxy-server',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1','--remote-debugging-port=0',
      '--user-data-dir='+profile,'about:blank'],{windowsHide:true,stdio:'ignore'});
    client=await connect(profile);
    const {send,run,on}=client;
    on('Runtime.exceptionThrown',event=>errors.push(event.exceptionDetails.text));
    on('Runtime.consoleAPICalled',event=>{if (event.type==='error') errors.push('console error');});
    on('Network.requestWillBeSent',({request})=>{
      if (/^https?:/.test(request.url)&&!request.url.startsWith(origin+'/')) external.push(request.url);
      if (request.method==='POST') posts.push(new URL(request.url).pathname);
    });
    for (const domain of ['Page','Runtime','Network']) await send(domain+'.enable');
    const size=(width,height=960)=>send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
    const click=(selector)=>run(s=>document.querySelector(s).click(),selector);
    const content=(selector)=>run(s=>document.querySelector(s)?.textContent || '',selector);
    const waitText=(selector,value)=>until(async ()=>(await content(selector)).includes(value),selector+' text');
    const input=(selector,value)=>run((s,value)=>{
      const node=document.querySelector(s);
      node.value=value;
      node.dispatchEvent(new Event('input',{bubbles:true}));
    },selector,value);
    const option=(selector,value)=>run((s,value)=>{
      const node=document.querySelector(s);
      node.value=value;
      node.dispatchEvent(new Event('change',{bubbles:true}));
    },selector,value);
    const screenshot=async name=>{
      const {data}=await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
      await fs.writeFile(path.join(proof,'xv005-'+name+'.png'),Buffer.from(data,'base64'));
    };
    const coord=selector=>run(key=>{
      const element=document.querySelector(key);
      element.scrollIntoView({block:'nearest'});
      const r=element.getBoundingClientRect();
      return {x:r.x+r.width/2,y:r.y+r.height/2};
    },selector);
    const pointer=(type,point)=>send('Input.dispatchMouseEvent',{
      type,...point,...(type==='mouseMoved'?{}:{button:'left',clickCount:1})});
    const scale=(selector)=>run(s=>parseFloat(getComputedStyle(document.querySelector(s)).scale),selector);
    const selectView=name=>click('[data-view='+name+']');
    const tabDelta=selector=>run(s=>{
      const parent=document.querySelector(s);
      const active=parent.querySelector('[aria-current=page],[aria-pressed=true]');
      const marker=parent.querySelector('.tab-indicator');
      const a=active.getBoundingClientRect(), b=marker.getBoundingClientRect();
      return {error:Math.max(...['x','y','width','height'].map(k=>Math.abs(a[k]-b[k]))),
              viewport:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth};
    },selector);
    const learn=()=>run(()=>{
      const field=document.querySelector('#learning-details-toggle');
      const shell=document.querySelector('#learning-details');
      return {checked:field.checked,expanded:field.getAttribute('aria-expanded'),open:shell.open,
        inert:document.querySelector('#learning-content').inert};
    });
    const waitLearning=(open)=>until(async ()=>{
      const v=await learn();
      return v.checked===open && v.expanded===String(open) && v.open===open && v.inert!==open;
    },'learning details '+open);
    const localSave=(kind,title)=>run((k,t)=>api('save',{kind:k,title:t,body:'XV-005 local fixture',draft:{}}),kind,title);

    await size(1280);
    await send('Page.navigate',{url:address});
    await until(()=>run(()=>window.xvReady),'client startup');
    await click('#example');
    await screenshot('main-1280');

    await suite.test('AC-01 Outer pointer and keyboard spring, inner dialog compression',async ()=>{
      const point=await coord('#example');
      await pointer('mouseMoved',point);
      await pause(730);
      assert.ok(Math.abs(await scale('#example')-1.04)<.008);
      await pointer('mousePressed',point);
      await pause(510);
      assert.ok(Math.abs(await scale('#example')-1.08)<.008);
      assert.ok(await run(()=>document.querySelectorAll('#example .press-highlight').length<=3));
      await pointer('mouseReleased',point);
      await pointer('mouseMoved',{x:2,y:140});
      await pause(740);
      assert.equal(await scale('#example'),1);
      await run(()=>document.querySelector('#example').focus());
      await send('Input.dispatchKeyEvent',{type:'keyDown',key:' ',code:'Space',windowsVirtualKeyCode:32});
      assert.equal(await run(()=>document.querySelector('#example').classList.contains('is-pressed')),true);
      await send('Input.dispatchKeyEvent',{type:'keyUp',key:' ',code:'Space',windowsVirtualKeyCode:32});
      await click('#open-search');
      await pause(630);
      const close=await coord('#dialog-content button');
      await pointer('mouseMoved',close);
      await pointer('mousePressed',close);
      await pause(180);
      assert.ok(Math.abs(await scale('#dialog-content button')-.97)<.006);
      await pointer('mouseReleased',close);
      await until(()=>run(()=>!document.querySelector('dialog').open),'dialog closes');
    });

    await suite.test('AC-02 Repeated submit, cancellation and successful check drawing',async ()=>{
      await selectView('settings');
      await waitText('#provider-help','Codex');
      await option('#ai-provider','antigravity');
      const ids=['ai-provider','cli-field','ai-cli-path','detect-cli','effort-field','ai-effort','model-field','ai-model',
       'list-models','test-model','provider-help','antigravity-login'];
      assert.equal(await run(keys=>keys.every(id=>document.getElementById(id)?.getClientRects().length),ids),true);
      await until(async()=> (await tabDelta('#navigation')).error<1,'settings selection settles');
      await screenshot('settings-antigravity');
      await option('#ai-provider','codex');
      await click('#ai-enabled');
      await run(()=>document.querySelector('#settings-form').requestSubmit());
      await waitText('#toast','设置已保存');
      await selectView('generator');
      await input('#requirement','模拟可取消的慢请求');
      const count=posts.filter(x=>x.endsWith('/compile/stream')).length;
      await run(()=>{for(let n=0;n<8;n++) document.querySelector('#generate').click();});
      await waitText('#generation-state','正在接收模型输出');
      assert.equal(await run(()=>document.querySelector('#generate').disabled),true);
      assert.equal(posts.filter(x=>x.endsWith('/compile/stream')).length,count+1);
      await click('#cancel-optimize');
      await waitText('#generation-state','已取消');
      await until(()=>run(()=>!document.querySelector('#generate').disabled),'button enabled again');
      assert.equal(await run(()=>document.querySelector('#generate').classList.contains('is-pending')),false);
      await input('#requirement','请做一个能在本地保存并核查结果的提示词工具。');
      await click('#generate');
      await waitText('#compiled-prompt','测试优化');
      const stroke=await run(()=>getComputedStyle(document.querySelector('.generate-check')).animationDuration);
      assert.equal(stroke,'0.42s');
    });

    await suite.test('AC-03 Navigation and library indicators retarget and fit each width',async ()=>{
      for (const width of [1280,720,360,320]) {
        await size(width);
        await run(()=>{for(const key of ['kb','settings','generator','library']) document.querySelector('[data-view='+key+']').click();});
        await run(()=>{for(const key of ['template','favorite','history']) document.querySelector('[data-kind='+key+']').click();});
        const nav=await until(async()=>{const v=await tabDelta('#navigation');return v.error<1?v:null;},'navigation alignment');
        const tabs=await until(async()=>{const v=await tabDelta('#library-tabs');return v.error<1?v:null;},'library alignment');
        assert.equal(nav.viewport,nav.scroll);
        assert.equal(tabs.viewport,tabs.scroll);
        widths.push({width,nav,tabs});
      }
      await size(720);
      await selectView('generator');
      await run(()=>{window.scrollTo(0,0);document.querySelector('#requirement').blur();});
      await pause(420);
      await until(async()=>!(await content('#toast')),'previous notice clears before narrow screenshot');
      await screenshot('narrow-720');
      await size(1280);
    });

    await suite.test('AC-04 Four list surfaces animate and discard outdated results',async ()=>{
      await selectView('kb');
      await until(()=>run(()=>document.querySelectorAll('.kb-card').length>=13),'knowledge long page');
      assert.ok(await run(()=>[...document.querySelectorAll('.kb-card')].slice(12).every(card=>card.getAnimations().length===0)));
      assert.ok(await run(()=>document.querySelectorAll('.knowledge-detail .lesson').length>0));
      await pause(570);
      await run(()=>window.scrollTo(0,0));
      await screenshot('kb-list');
      await input('#kb-query','无人使用的测试查询zz98765');
      await waitText('#kb-content','没有匹配');
      await input('#kb-query','reframe');
      await input('#kb-query','sharpen');
      await until(()=>run(()=>Boolean(document.querySelector('.kb-card[data-id=sharpen]'))),'latest knowledge search');
      await until(()=>run(()=>Boolean(document.querySelector('#kb-bookmark'))),'knowledge bookmark');
      assert.equal(await run(()=>getComputedStyle(document.querySelector('#kb-bookmark')).height),'28px');

      await localSave('favorite','XV-005 删除测试');
      await localSave('favorite','XV-005 保留测试');
      await selectView('library');
      await click('[data-kind=favorite]');
      await waitText('#library-content','XV-005 删除测试');
      assert.ok(await run(()=>document.querySelectorAll('#library-content .entry').length>=2));
      await run(()=>{
        const card=[...document.querySelectorAll('#library-content .entry')].find(row=>row.textContent.includes('删除测试'));
        [...card.querySelectorAll('button')].find(button=>button.textContent==='删除').click();
      });
      await run(()=>[...document.querySelectorAll('#dialog button')].find(button=>button.textContent==='确认删除').click());
      await until(async()=>!(await content('#library-content')).includes('删除测试'),'deleted card leaves grid');
      await waitText('#library-content','保留测试');

      await click('#open-search');
      await input('#global-query','没有这条zz');
      await input('#global-query','sharpen');
      await waitText('#dialog-content .stack','Sharpen');
      assert.ok(await run(()=>document.querySelectorAll('#dialog-content .stack button').length>0));
      await input('#global-query','');
      assert.equal(await run(()=>document.querySelectorAll('#dialog-content .stack button').length),0);
    });

    await suite.test('AC-05 Dialog and toast can interrupt exit and leave cleanly',async ()=>{
      await run(()=>document.querySelector('dialog').dispatchEvent(new Event('cancel',{cancelable:true})));
      assert.equal(await run(()=>document.querySelector('dialog').classList.contains('is-leaving')),true);
      await click('#open-search');
      await until(()=>run(()=>document.querySelector('dialog').open&&!document.querySelector('dialog').classList.contains('is-leaving')),'dialog reopened');
      await click('#dialog-content button');
      await until(()=>run(()=>!document.querySelector('dialog').open),'dialog finished leaving');

      await run(()=>toast('第一条临时通知'));
      await until(()=>run(()=>document.querySelector('#toast').classList.contains('is-leaving')),'notice begins exit');
      await run(()=>toast('第二条临时通知'));
      assert.equal(await content('#toast'),'第二条临时通知');
      assert.equal(await run(()=>document.querySelector('#toast').classList.contains('is-leaving')),false);
      await until(async()=>!(await content('#toast')),'notice fully cleared');
    });

    await suite.test('AC-06 Learning details default, inert state, switch burst and history',async ()=>{
      await selectView('generator');
      await waitLearning(false);
      await until(async()=> (await tabDelta('#navigation')).error<1,'main selection settles');
      const focusResult=()=>run(()=>{
        const node=document.querySelector('#optimizer-result');
        window.scrollTo(0,node.getBoundingClientRect().top+scrollY-92);
      });
      await focusResult();
      await screenshot('result-details-off');
      await click('#learning-details-toggle');
      await waitLearning(true);
      await until(()=>run(()=>!document.querySelector('#learning-content').classList.contains('is-folding')),'details settles');
      assert.equal(await run(()=>document.querySelectorAll('#learning-content > .lesson').length),4);
      await until(()=>run(()=>parseFloat(getComputedStyle(document.querySelector('#learning-details-toggle'),'::before').translate)>=31.9),'checked switch thumb on the right');
      await focusResult();
      await screenshot('result-details-on');
      await run(async ()=>{
        const t=document.querySelector('#learning-details-toggle');
        for(let i=0;i<8;i++){
          t.click();
          await new Promise(resolve=>setTimeout(resolve,65));
        }
      });
      await waitLearning(true);
      await click('#learning-details-toggle');
      await waitLearning(false);
      await until(()=>run(()=>Math.abs(parseFloat(getComputedStyle(document.querySelector('#learning-details-toggle'),'::before').translate))<.1),'unchecked switch thumb on the left');
      assert.equal(await run(()=>{
        const link=document.querySelector('#learning-content a');
        link?.focus();
        return document.activeElement===link;
      }),false);
      await click('#learning-details-toggle');
      await click('#retry-optimize');
      await waitText('#generation-state','已优化并保存');
      await waitLearning(true);
      await input('#refine-input','继续修改并保持要点简洁');
      await click('#refine-submit');
      await waitText('#compiled-prompt','精简测试结果');
      await waitLearning(true);
      await selectView('library');
      await click('[data-kind=history]');
      await waitText('#library-content','测试优化');
      await run(()=>{
        const reuse=[...document.querySelectorAll('#library-content button')].find(b=>b.textContent==='复用');
        reuse.click();
      });
      await waitLearning(true);
      await send('Page.reload');
      await until(()=>run(()=>window.xvReady),'full reload');
      await selectView('library'); await click('[data-kind=history]');
      await waitText('#library-content','测试优化');
      await run(()=>[...document.querySelectorAll('#library-content button')].find(b=>b.textContent==='复用').click());
      await waitLearning(false);
    });

    await suite.test('AC-07/08 Reduced motion and forced colors preserve native behavior',async ()=>{
      await send('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]});
      await run(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      const fold=await run(()=>{
        if (!matchMedia('(prefers-reduced-motion: reduce)').matches) throw Error('Reduced motion not set');
        document.querySelector('#learning-details-toggle').click();
        return document.querySelector('#learning-content').getAnimations().map(a=>a.effect.getTiming().duration);
      });
      assert.ok(fold.includes(150));
      await waitLearning(true);
      const reduced=await run(()=>{
        const b=document.querySelector('#generate');
        b.classList.add('is-pending');
        const spinner=getComputedStyle(b.querySelector('.generate-core'),'::before').animationDuration;
        b.classList.remove('is-pending');
        return spinner;
      });
      assert.equal(reduced,'1.6s');
      await send('Emulation.setEmulatedMedia',{features:[{name:'forced-colors',value:'active'}]});
      assert.equal(await run(()=>getComputedStyle(document.querySelector('#learning-details-toggle')).appearance),'auto');
    });

    await suite.test('AC-09 Offline CSP and console stay clean',async ()=>{
      assert.deepEqual(errors,[]);
      assert.deepEqual(external,[]);
      await fs.writeFile(path.join(proof,'xv005-motion-checks.json'),JSON.stringify({widths,errors,external},null,2)+'\n');
    });
  }finally{
    if(client){await client.send('Browser.close').catch(()=>{});client.close();}
    await stop(browser).catch(()=>{});
    await stop(server).catch(()=>{});
    const [resolved,parent]=await Promise.all([fs.realpath(dir),fs.realpath(proof)]);
    assert.ok(resolved.startsWith(parent+path.sep));
    await fs.rm(resolved,{recursive:true,force:true,maxRetries:10,retryDelay:180});
  }
});
