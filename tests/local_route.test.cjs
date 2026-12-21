'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const {test} = require('node:test');
const {root, edge, once, pause, until, connect} = require('./edge_harness.cjs');

const proof = process.env.XV008_DISPATCH_PROOF || path.join(root,'build','.proof');


test('Local preview follows input and mode changes', {timeout:45000}, async()=>{
  await fs.mkdir(proof,{recursive:true});
  const folder=await fs.mkdtemp(path.join(proof,'local-route-edge-'));
  const profile=path.join(folder,'profile');
  const fixture=spawn(path.join(root,'.venv','Scripts','python.exe'),
    ['-B','tests/fixture_ui.py','--data-dir',path.join(folder,'隔离 数据')],{cwd:root,windowsHide:true,stdio:['ignore','pipe','pipe']});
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
    await width(1280);
    await send('Page.navigate',{url:url});
    await until(()=>run(()=>window.xvReady),'Xv ready');
    async function enter(value) {
      await run(text=>{
        const field=document.querySelector('#requirement');
        field.value=text;
        field.dispatchEvent(new Event('input',{bubbles:true}));
      },value);
    }
    await waitForText('#skill-preview-list','Agent');
    await click('#local-first');
    await enter('帮我画个白裙少女');
    await waitForText('#skill-preview-list','image-prompting');
    await enter('分析芙宁娜为什么孤独');
    await waitForText('#skill-preview-list','xv-analysis');
    await click('#local-first');
    await waitForText('#skill-preview-list','Agent');
    await click('#local-first');
    await enter('手机壁纸');
    await waitForText('#skill-preview-list','wallpaper-composition');
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
  } finally {
    if (client) await client.send("Browser.close").catch(()=>{});
    client?.close();
    for (const child of [browser,fixture]) if (child && child.exitCode===null) {
      const ended=once(child,'exit',{signal:AbortSignal.timeout(6000)});
      child.kill();
      await ended.catch(()=>{});
    }
    const rel=path.relative(proof,folder);
    assert.ok(rel.startsWith('local-route-edge-')&&!rel.includes(path.sep));
    await fs.rm(folder,{recursive:true,force:true,maxRetries:5,retryDelay:150});
  }
});
