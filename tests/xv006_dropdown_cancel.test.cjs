'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const {test} = require('node:test');
const {setTimeout:pause} = require('node:timers/promises');

const root = path.resolve(__dirname,'..');
const proof = process.env.XV006_PROOF || path.join(root,'build','.proof');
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

function event(response,value) {
  if (!response.destroyed) response.write('data: '+JSON.stringify(value)+'\n\n');
}

function compilation(text,operation) {
  return {id:operation,requirement:text,target:'generic',compiled_prompt:'提示词 '+text,
    intent_summary:'学习 '+text,sources:[],key_differences:['核对目标'],learned_terms:[]};
}

async function mockServer() {
  const files = Object.fromEntries(await Promise.all(
    ['index.html','style.css','app.js'].map(async name=>[name,await fs.readFile(path.join(root,'web',name),'utf8')])));
  let provider='codex', deferredSettings;
  const requests = {runs:new Map(), cancels:[], settings:0, stopped:[], nativeAborts:[]};
  const config=()=>({enabled:true,provider,model:'',endpoint:'',profiles:{},key_status:{},config_version:'fixture'});
  const targets={generic:'通用',codex:'Codex',gpt:'GPT',gemini:'Gemini',antigravity:'Antigravity'};
  const modelList=[
    {id:'antigravity-alpha',label:'Alpha 高精度'},
    {id:'antigravity-beta',label:'Beta 日常使用'},
    {id:'antigravity-long-model',label:'通用模型'}
  ];
  const server = http.createServer(async (req,res)=>{
    const route = new URL(req.url,'http://localhost').pathname;
    const json = (value)=>{if (!res.destroyed) res.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify(value));};
    if (req.method==='GET' && route==='/') {
      return res.writeHead(200,{'Content-Type':'text/html; charset=utf-8',
        'Content-Security-Policy':"default-src 'self'; object-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'"})
        .end(files['index.html'].replace(/(<meta name="xv-token" content=")[^"]*"/,'$1fixture-token"'));
    }
    if (route==='/web/app.js' || route==='/web/style.css') {
      return res.writeHead(200,{'Content-Type':route.endsWith('.js')?'text/javascript':'text/css'}).end(files[path.basename(route)]);
    }
    if (route==='/favicon.ico') return res.writeHead(204).end();
    let body;
    if (req.method==='POST') {
      let raw='';
      for await (const piece of req) raw+=piece;
      body=JSON.parse(raw);
    }
    if (route==='/api/settings') {
      if (req.method==='POST') provider=body.provider;
      if (req.method==='GET') {
        ++requests.settings;
        if (deferredSettings) {
          const held=deferredSettings;
          deferredSettings=null;
          await held;
        }
      }
      return json(config());
    }
    if (route==='/api/providers') return json({targets});
    if (route==='/api/kb') return json({entries:[],notes:{},more:false});
    if (route==='/api/model/list') return json({models:modelList});
    if (route==='/api/heartbeat') return json({ok:true});
    if (route==='/api/cancel') {
      const run=requests.runs.get(body.operation);
      requests.cancels.push({operation:body.operation,registered:Boolean(run?.registered)});
      if (run?.registered && !run.stopped) {
        run.stopped=true;
        clearInterval(run.timer);
        requests.stopped.push(body.operation);
      }
      return json({ok:true});
    }
    if (route==='/api/compile/stream') {
      const mode=body.requirement;
      const operation=body.operation;
      res.writeHead(200,{'Content-Type':'text/event-stream','Cache-Control':'no-store'});
      const run={operation,registered:mode!=='提前取消',stopped:false,response:res,ticks:0};
      requests.runs.set(operation,run);
      res.once('close',()=>{
        clearInterval(run.timer);
        if (!res.writableEnded) requests.nativeAborts.push(operation);
      });
      event(res,{type:'connected'});
      if (run.registered) event(res,{type:'started'});
      if (['迟到数据','按钮取消'].includes(mode)) {
        event(res,{type:'thinking'});
        run.timer=setInterval(()=>{
          ++run.ticks;
          event(res,{type:'delta',text:'活跃'});
        },35);
      } else if (mode!=='提前取消') {
        event(res,{type:'result',value:compilation(mode,operation)});
        res.end();
      }
      return;
    }
    json({});
  });
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  return {
    origin:'http://127.0.0.1:'+server.address().port,requests,
    holdSettings() {
      let release;
      deferredSettings=new Promise(resolve=>{release=resolve;});
      return release;
    },
    late(run,label='旧结果应被丢弃') {
      event(run.response,{type:'delta',text:'迟到的片段'});
      event(run.response,{type:'result',value:compilation(label,run.operation)});
      run.response.end();
    },
    close(){server.closeAllConnections();return new Promise(resolve=>server.close(resolve));}
  };
}

async function stop(browser) {
  if (browser?.exitCode===null && !browser.killed) {
    const stopped=once(browser,'exit',{signal:AbortSignal.timeout(4500)});
    browser.kill();
    await stopped;
  }
}

test('XV-006 Glass dropdowns and generation cancellation in Edge',{timeout:100000},async suite=>{
  await fs.mkdir(proof,{recursive:true});
  const directory=await fs.mkdtemp(path.join(proof,'xv006-edge-'));
  const profile=path.join(directory,'profile');
  await fs.mkdir(profile);
  const mock=await mockServer();
  const {requests}=mock;
  const errors=[],external=[],widths=[],phaseEvidence={};
  let browser,client;
  try {
    browser=spawn(edge,['--headless=new','--disable-gpu','--disable-background-networking','--disable-component-update',
      '--no-first-run','--disable-extensions','--disable-sync','--no-proxy-server',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
      '--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{windowsHide:true,stdio:'ignore'});
    client=await connect(profile);
    const {send,run,on}=client;
    on('Runtime.exceptionThrown',event=>errors.push(event.exceptionDetails.text));
    on('Runtime.consoleAPICalled',event=>{if (event.type==='error') errors.push('console error');});
    on('Network.requestWillBeSent',({request})=>{
      if (/^https?:/.test(request.url)&&!request.url.startsWith(mock.origin+'/')) external.push(request.url);
    });
    for (const domain of ['Page','Runtime','Network']) await send(domain+'.enable');
    const size=(width,height=990)=>send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});
    const click=selector=>run(s=>document.querySelector(s).click(),selector);
    const pointer=async selector=>{
      const [x,y]=await run(s=>{
        const e=document.querySelector(s);
        e.scrollIntoView({block:'nearest'});
        const r=e.getBoundingClientRect();
        return [Math.round(r.left+r.width/2),Math.round(r.top+r.height/2)];
      },selector);
      for (const type of ['mouseMoved','mousePressed','mouseReleased']) {
        await send('Input.dispatchMouseEvent',{type,x,y,button:type==='mouseMoved'?'none':'left',clickCount:1});
      }
    };
    const key=async k=>{
      const codes={ArrowDown:40,ArrowUp:38,Home:36,End:35,Enter:13,Escape:27,' ':32};
      const fields={key:k,windowsVirtualKeyCode:codes[k],nativeVirtualKeyCode:codes[k]};
      await send('Input.dispatchKeyEvent',{type:'keyDown',...fields});
      await send('Input.dispatchKeyEvent',{type:'keyUp',...fields});
    };
    const contents=selector=>run(s=>document.querySelector(s).textContent,selector);
    const value=selector=>run(s=>document.querySelector(s).value,selector);
    const visible=selector=>run(s=>Boolean(document.querySelector(s)?.getClientRects().length),selector);
    const waitText=(selector,text)=>until(async()=>(await contents(selector)).includes(text),selector+' '+text);
    const put=(selector,text)=>run((s,v)=>{
      const input=document.querySelector(s);
      input.value=v;
      input.dispatchEvent(new Event('input',{bubbles:true}));
    },selector,text);
    const combo=id=>'[role=combobox][aria-controls="'+id+'-glass-list"]';
    const list=id=>'#'+id+'-glass-list';
    const option=(id,index)=>list(id)+' [role=option]:nth-child('+(index+1)+')';
    const open=id=>until(()=>run(sel=>document.querySelector(sel)?.getAttribute('aria-expanded')==='true',combo(id)),id+' open');
    const closed=id=>until(async()=>!await visible(list(id)),id+' closed');
    const shot=async name=>{
      const {data}=await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
      await fs.writeFile(path.join(proof,'xv006-'+name+'.png'),Buffer.from(data,'base64'));
    };
    const tab=async name=>{await click('[data-view="'+name+'"]');};
    const check=(input,on)=>run((s,wanted)=>{
      const field=document.querySelector(s);
      if (field.checked!==wanted) field.click();
    },input,on);
    const learn=on=>check('#learning-details-toggle',on);
    const generate=async text=>{
      await put('#requirement',text);
      await click('#generate');
    };
    const outcome=text=>waitText('#compiled-prompt','提示词 '+text);
    const latest=async prior=>{
      await until(()=>requests.runs.size>prior,'compile request '+(prior+1));
      return Array.from(requests.runs.values()).at(-1);
    };
    await send('Page.addScriptToEvaluateOnNewDocument',{source:[
      'window.xv006AbortSignals = [];',
      'const rawXv006Fetch = window.fetch.bind(window);',
      'window.fetch = (input, options) => {',
      '  if (input === "/api/compile/stream") {',
      '    const {requirement, operation} = JSON.parse(options.body);',
      '    options.signal?.addEventListener("abort", () => window.xv006AbortSignals.push(operation));',
      '    if (["迟到数据","提前取消"].includes(requirement)) return rawXv006Fetch(input,{...options,signal:undefined});',
      '  }',
      '  return rawXv006Fetch(input,options);',
      '};'
    ].join('\n')});
    await size(1280);
    await send('Page.navigate',{url:mock.origin+'/'});
    await until(()=>run(()=>window.xvReady),'Xv ready');

    await suite.test('all seven entries keep native controls and synchronize choice, focus and state',async()=>{
      assert.deepEqual(await run(()=>Array.from(document.querySelectorAll('select'),el=>[el.id,
        getComputedStyle(el).clipPath==='inset(50%)',el.tabIndex,el.getAttribute('aria-hidden')])),
        ['tool','kb-category','ai-provider','ai-thinking','ai-effort','ai-currency'].map(id=>[id,true,-1,'true']));
      assert.equal(await run(()=>document.querySelectorAll('[role=combobox]').length),7);
      assert.equal(await run(()=>document.querySelector('#ai-model').hasAttribute('list')),false);
      assert.equal(await run(()=>document.querySelector('#ai-models').tagName),'DATALIST');
      await run(()=>{document.querySelector('#tool').value='gemini';});
      assert.equal((await contents(combo('tool'))).trim(),'Gemini');
      await run(()=>{document.querySelector('#tool').value='generic';});
      await pointer(combo('tool'));
      await open('tool');
      const frame=await run(()=>document.querySelector('#tool-glass-list').parentElement.getAnimations()[0]?.effect.getTiming().duration===290);
      assert.equal(frame,true);
      const delays=await run(()=>Array.from(document.querySelector('#tool-glass-list').children,
        item=>item.getAnimations()[0]?.effect.getTiming().delay));
      assert.deepEqual(delays,[0,27,54,81,108]);
      await pause(470);
      const properties=await run(()=>{
        const list=document.querySelector('#tool-glass-list'), panel=list.parentElement;
        const trigger=document.querySelector('[aria-controls="tool-glass-list"]');
        const css=getComputedStyle(panel), row=list.querySelector('[aria-selected=true]');
        return {panel:[css.backgroundColor,css.backdropFilter,css.borderRadius,css.overflow],list:getComputedStyle(list).borderRadius,
          check:getComputedStyle(row.querySelector('.glass-option-check')).color,row:row.getBoundingClientRect().height,
          gap:panel.getBoundingClientRect().top-trigger.getBoundingClientRect().bottom,trigger:trigger.offsetHeight};
      });
      assert.deepEqual(properties.panel,['rgba(255, 255, 255, 0.72)','blur(10.25px) saturate(1.5)','24px','visible']);
      assert.equal(properties.list,'18px');
      assert.equal(properties.check,'rgb(50, 145, 255)');
      assert.ok(properties.row>=40 && Math.abs(properties.gap-12)<3 && properties.trigger===48);
      await shot('select-tool-open');
      await key('End');
      await key('ArrowUp');
      await key('Enter');
      assert.equal(await value('#tool'),'gemini');
      await closed('tool');
      await run(s=>document.querySelector(s).focus(),combo('tool'));
      await key(' ');
      await open('tool');
      await key('Home');
      await key(' ');
      assert.equal(await value('#tool'),'generic');
      await closed('tool');
      await tab('kb');
      await pointer(combo('kb-category'));
      await open('kb-category');
      await pointer(option('kb-category',2));
      assert.equal(await value('#kb-category'),'技能');
      await tab('settings');
      await until(async()=>Boolean(await contents('#provider-help')),'settings loaded');
      await pointer(combo('ai-provider'));
      await open('ai-provider');
      await pointer(option('ai-provider',2));
      await pointer(combo('ai-thinking'));
      await pointer(option('ai-thinking',2));
      await until(()=>run(s=>document.querySelector(s).disabled,combo('ai-effort')),'disabled effort');
      await pointer(combo('ai-thinking'));
      await pointer(option('ai-thinking',1));
      assert.equal(await run(s=>document.querySelector(s).disabled,combo('ai-effort')),false);
      await pointer(combo('ai-effort'));
      await open('ai-effort');
      await key('End');
      await key('Enter');
      assert.equal(await value('#ai-effort'),'max');
      await click('#price-field summary');
      await pointer(combo('ai-currency'));
      await open('ai-currency');
      await key('End');
      await key('Enter');
      assert.equal(await value('#ai-currency'),'USD');
    });

    await suite.test('model list filters ID and label, retains free input and preserves Antigravity entry',async()=>{
      await run(()=>window.scrollTo(0,0));
      await pointer(combo('ai-provider'));
      await pointer(option('ai-provider',1));
      await click('#settings-form [type=submit]');
      await until(()=>run(()=>document.querySelector('#toast').textContent.includes('设置已保存')),'Antigravity saved');
      const fields=['#ai-provider','#cli-field','#ai-cli-path','#detect-cli','#effort-field','#ai-effort',
        '#model-field','#ai-model','#list-models','#test-model','#provider-help','#antigravity-login'];
      assert.equal(await run(ids=>ids.filter(id=>{
        const field = document.querySelector(id);
        const labelControl = field.matches('select') ?
          document.querySelector('[aria-controls="'+field.id+'-glass-list"]') : field;
        return Boolean(labelControl.getClientRects().length);
      }).length,fields),12);
      await pointer(combo('ai-provider'));
      await open('ai-provider');
      await pause(340);
      await shot('select-provider-open');
      await key('Escape');
      await click('#list-models');
      await until(()=>run(()=>document.querySelector('#ai-models').options.length===3),'models loaded');
      await open('ai-model');
      await pointer('.glass-model-arrow');
      await closed('ai-model');
      await run(()=>{document.querySelector('#ai-model').value='antigravity-alpha';});
      await pointer('.glass-model-arrow');
      await open('ai-model');
      await pause(360);
      assert.equal(await run(()=>{
        const field=document.querySelector('#ai-model').getBoundingClientRect();
        const arrow=document.querySelector('.glass-model-arrow').getBoundingClientRect();
        return arrow.left>field.left && arrow.right<=field.right && arrow.top>=field.top-1 && arrow.bottom<=field.bottom+1;
      }),true);
      await shot('select-model-open');
      await put('#ai-model','日常');
      assert.equal(await contents(list('ai-model')),'antigravity-betaBeta 日常使用');
      await key('ArrowDown');
      await key('Enter');
      assert.equal(await value('#ai-model'),'antigravity-beta');
      await closed('ai-model');
      await put('#ai-model','manual-id');
      assert.equal(await value('#ai-model'),'manual-id');
      await closed('ai-model');
      await put('#ai-model','');
      assert.equal(await value('#ai-model'),'');
      await open('ai-model');
      await key('Escape');
      await closed('ai-model');
    });

    await suite.test('rapid flips, viewport placement, outside close and reduced motion',async()=>{
      for (const width of [1280,720,360,320]) {
        const height=width===1280 ? 990 : 750;
        await size(width,height);
        await tab('generator');
        await run(()=>window.scrollTo(0,0));
        await pointer(combo('tool'));
        await open('tool');
        await pause(310);
        const layout=await run(()=>{
          const panel=document.querySelector('#tool-glass-list').parentElement;
          const host=document.querySelector('[aria-controls="tool-glass-list"]').closest('.glass-field');
          const area=panel.getBoundingClientRect(), anchor=host.getBoundingClientRect();
          return {view:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth,left:area.left,
            right:area.right,top:area.top,bottom:area.bottom,width:area.width,anchor:anchor.width,flipped:panel.classList.contains('opens-up')};
        });
        assert.ok(layout.left>=15 && layout.right<=layout.view-15 && layout.top>=15 && layout.bottom<=height-15,
          'viewport bounds '+JSON.stringify(layout));
        assert.equal(layout.flipped,width!==1280);
        assert.ok(layout.width<=layout.anchor+1 && layout.scroll<=layout.view+1);
        widths.push({...layout,viewport:width});
        if (width===720) await shot('narrow-720');
        await click(combo('tool'));
        await click(combo('tool'));
        await open('tool');
        assert.equal(await run(()=>Array.from(document.querySelectorAll('.glass-picker')).filter(el=>!el.hidden).length),1);
        await pointer('#requirement');
        await closed('tool');
      }
      await size(1280);
      await send('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]});
      await run(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      const reduced=await run(()=>{
        document.querySelector('[role=combobox][aria-controls="tool-glass-list"]').click();
        const list=document.querySelector('#tool-glass-list');
        return [list.parentElement.getAnimations()[0],list.firstElementChild.getAnimations()[0]].map(animation=>({
          duration:animation.effect.getTiming().duration, frames:animation.effect.getKeyframes()}));
      });
      for (const animation of reduced) {
        assert.equal(animation.duration,150);
        assert.equal(animation.frames.some(frame=>'transform' in frame || 'filter' in frame),false);
      }
      await open('tool');
      await click(combo('tool'));
      await closed('tool');
      await send('Emulation.setEmulatedMedia',{features:[]});
    });

    await suite.test('default closed learning details allow normal optimization',async()=>{
      await generate('默认关闭正常运行');
      await outcome('默认关闭正常运行');
      assert.deepEqual(await run(()=>[document.querySelector('#learning-details-toggle').checked,
        document.querySelector('#learning-details-toggle').getAttribute('aria-expanded'),
        document.querySelector('#learning-content').inert]),[false,'false',true]);
    });

    await suite.test('closing during settings aborts before dispatch',async()=>{
      await learn(true);
      const expectedSettings=requests.settings+1, previousRuns=requests.runs.size;
      const release=mock.holdSettings();
      try {
        await generate('设置读取阶段');
        await until(()=>requests.settings===expectedSettings,'delayed settings started');
        await learn(false);
        await waitText('#generation-state','已取消当前生成');
        release();
        await pause(160);
        assert.equal(requests.runs.size,previousRuns);
        assert.equal(await contents('#compiled-prompt'),'提示词 默认关闭正常运行');
        assert.equal(await run(()=>document.querySelector('#generate').disabled),false);
        phaseEvidence.settings={received:true,compileDispatched:false};
      } finally {release();}
    });

    await suite.test('closing before started retries cancel with the same operation after registration',async()=>{
      await learn(true);
      const total=requests.runs.size;
      await generate('提前取消');
      const old=await latest(total);
      await learn(false);
      await waitText('#generation-state','已取消当前生成');
      await until(()=>requests.cancels.some(item=>item.operation===old.operation && !item.registered),'cancel before registration');
      old.registered=true;
      await until(()=>old.stopped,'retry reached registered operation');
      event(old.response,{type:'started'});
      await until(()=>requests.cancels.filter(item=>item.operation===old.operation && item.registered).length>=2,'late started triggers fallback cancel');
      mock.late(old);
      assert.equal(await run(operation=>window.xv006AbortSignals.includes(operation),old.operation),true);
      assert.equal(await contents('#compiled-prompt'),'提示词 默认关闭正常运行');
      phaseEvidence.beforeStarted={operation:old.operation,acknowledgedBeforeRegistration:true,retried:true,stopped:true};
    });

    await suite.test('summary closes and cancels active provider; reopening cannot render late stream data',async()=>{
      await learn(true);
      const total=requests.runs.size;
      await generate('迟到数据');
      const old=await latest(total);
      await waitText('#generation-state','正在接收模型输出');
      await click('#learning-details > summary');
      await learn(true);
      await until(()=>old.stopped,'active model received matching cancellation');
      const ticks=old.ticks;
      mock.late(old);
      await pause(480);
      assert.equal(old.ticks,ticks);
      assert.equal(await contents('#compiled-prompt'),'提示词 默认关闭正常运行');
      assert.match(await contents('#learning-content'),/学习 默认关闭正常运行/);
      assert.doesNotMatch(await contents('#learning-content'),/旧结果应被丢弃|迟到的片段/);
      assert.equal(await contents('#generation-state'),'已取消当前生成');
      assert.deepEqual(await run(()=>[document.querySelector('#generate').disabled,document.querySelector('#generate').classList.contains('is-pending'),
        document.querySelector('#learning-details-toggle').getAttribute('aria-expanded')]),[false,false,'true']);
      assert.equal(await run(operation=>window.xv006AbortSignals.includes(operation),old.operation),true);
      await size(1280,1210);
      await run(()=>window.scrollTo(0,105));
      await shot('learning-cancel-reopen');
      await generate('取消后重新优化');
      await outcome('取消后重新优化');
      assert.match(await contents('#learning-content'),/学习 取消后重新优化/);
      phaseEvidence.active={operation:old.operation,stopped:true,lateDeltaAndResultSent:true,staleWrites:0,nextRunPassed:true};
    });

    await suite.test('cancel button aborts the actual HTTP stream and blocks the model',async()=>{
      const total=requests.runs.size;
      await generate('按钮取消');
      const old=await latest(total);
      await waitText('#generation-state','正在接收模型输出');
      await click('#cancel-optimize');
      await waitText('#generation-state','已取消当前生成');
      await until(()=>old.stopped && requests.nativeAborts.includes(old.operation),'native HTTP abort and backend cancel');
      assert.equal(await contents('#compiled-prompt'),'提示词 取消后重新优化');
      assert.equal(await run(operation=>window.xv006AbortSignals.includes(operation),old.operation),true);
      phaseEvidence.button={operation:old.operation,connectionClosed:true,stopped:true};
    });

    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    await fs.writeFile(path.join(proof,'xv006-edge-checks.json'),JSON.stringify({
      browser:'Microsoft Edge',widths,phaseEvidence,consoleErrors:errors.length,externalRequests:external.length,
      cancels:requests.cancels
    },null,2)+'\n');
  } finally {
    client?.close();
    await stop(browser);
    await mock.close();
    if (path.dirname(path.resolve(directory))===path.resolve(proof) && path.basename(directory).startsWith('xv006-edge-')) {
      await fs.rm(directory,{recursive:true,force:true,maxRetries:10,retryDelay:150});
    }
  }
});
