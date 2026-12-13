'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const path = require('node:path');
const { test } = require('node:test');
const { setTimeout: delay } = require('node:timers/promises');

const root = path.join(__dirname, '..');
const proof = path.join(root, 'build', '.proof');
const edge = process.env.XV_EDGE || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';

async function waitFor(check, label, timeout = 6500) {
  const end = Date.now() + timeout;
  do {
    const value = await check();
    if (value) return value;
    await delay(65);
  } while (Date.now() < end);
  throw new Error('Timed out: ' + label);
}

function startServer(profile) {
  const process = spawn(path.join(root, '.venv', 'Scripts', 'python.exe'),
    ['-B', 'tests/fixture_ui.py', '--data-dir', path.join(profile, '测试 数据')], {
      cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']
    });
  let output = '';
  const url = new Promise((resolve, reject) => {
    process.stdout.on('data', (part) => {
      output += part.toString('utf8');
      const address = /^http:\/\/127\.0\.0\.1:\d+\/app\/[A-Za-z0-9_-]+\/$/m.exec(output);
      if (address) resolve(address[0]);
    });
    process.on('error', reject);
    process.on('exit', (code) => reject(new Error('Local server exited: ' + code)));
  });
  process.stderr.on('data', (part) => { output += part.toString('utf8'); });
  return { url, process };
}

async function devTools(profile) {
  const port = await waitFor(async () => {
    try {
      return (await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split(/\r?\n/)[0];
    } catch {
      return '';
    }
  }, 'Edge DevTools port', 10000);
  const targets = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
  const socket = new WebSocket(targets.find(({type}) => type === 'page').webSocketDebuggerUrl);
  await once(socket, 'open', {signal: AbortSignal.timeout(5000)});
  const pending = new Map();
  const listeners = new Map();
  let id = 0;
  socket.addEventListener('message', ({data}) => {
    const message = JSON.parse(data);
    if (message.method) listeners.get(message.method)?.(message.params);
    const request = pending.get(message.id);
    if (!request) return;
    pending.delete(message.id);
    clearTimeout(request.timer);
    if (message.error) request.reject(new Error(JSON.stringify(message.error)));
    else request.resolve(message.result);
  });
  function send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const requestId = ++id;
      const timer = setTimeout(() => { pending.delete(requestId); reject(new Error(method + ' timed out')); }, 5000);
      pending.set(requestId, {resolve, reject, timer});
      socket.send(JSON.stringify({id: requestId, method, params}));
    });
  }
  async function run(fn, ...args) {
    const {result, exceptionDetails} = await send('Runtime.evaluate', {
      expression: '(' + fn.toString() + ')(...' + JSON.stringify(args) + ')',
      returnByValue: true, awaitPromise: true
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  }
  return {run, send, on: (method, listener) => listeners.set(method, listener), close: () => socket.close()};
}

async function stop(process) {
  if (!process || process.exitCode !== null || process.killed) return;
  const exited = once(process, 'exit', {signal: AbortSignal.timeout(4500)});
  process.kill();
  await exited;
}

test('Xv V2 browser workflow with a local model fixture', {timeout: 95000}, async (suite) => {
  await fs.mkdir(proof, {recursive: true});
  const temporary = await fs.mkdtemp(path.join(proof, 'ui-case-'));
  const profile = path.join(temporary, 'edge');
  await fs.mkdir(profile);
  const errors = [];
  const requests = [];
  let backend, browser, client;

  try {
    backend = startServer(temporary);
    const url = await backend.url;
    const origin = new URL(url).origin;
    browser = spawn(edge, ['--headless=new', '--disable-gpu', '--no-first-run', '--disable-extensions',
      '--disable-background-networking', '--disable-component-update', '--disable-sync', '--no-proxy-server',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
      '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank'], {
      windowsHide: true, stdio: 'ignore'
    });
    client = await devTools(profile);
    const {run, send, on} = client;
    on('Runtime.exceptionThrown', (entry) => errors.push(entry.exceptionDetails.text));
    on('Runtime.consoleAPICalled', (event) => {
      if (event.type === 'error') errors.push(event.args.map((arg) => arg.value || arg.description).join(' '));
    });
    on('Log.entryAdded', ({entry}) => { if (entry.level === 'error') errors.push(entry.text); });
    on('Network.requestWillBeSent', ({request}) => requests.push(request.url));
    for (const command of ['Runtime.enable', 'Log.enable', 'Page.enable', 'Network.enable']) await send(command);
    await send('Emulation.setDeviceMetricsOverride', {width: 1280, height: 850, deviceScaleFactor: 1, mobile: false});
    await send('Browser.grantPermissions', {origin, permissions: ['clipboardReadWrite', 'clipboardSanitizedWrite']});
    await send('Browser.setDownloadBehavior', {behavior: 'allow', downloadPath: temporary});

    const click = (selector) => run((key) => document.querySelector(key).click(), selector);
    const clickPointer = async (selector) => {
      await send('Page.bringToFront');
      const point = await run((key) => {
        const button = document.querySelector(key);
        button.scrollIntoView({block: 'center'});
        const {x, y, width, height} = button.getBoundingClientRect();
        return {x: x + width / 2, y: y + height / 2};
      }, selector);
      await send('Input.dispatchMouseEvent', {...point, type: 'mousePressed', button: 'left', clickCount: 1});
      await send('Input.dispatchMouseEvent', {...point, type: 'mouseReleased', button: 'left', clickCount: 1});
    };
    const getText = (selector) => run((key) => document.querySelector(key)?.textContent || '', selector);
    const put = (selector, value) => run((key, value) => {
      const input = document.querySelector(key);
      input.value = value;
      input.dispatchEvent(new Event('input', {bubbles: true}));
    }, selector, value);
    const awaitText = (selector, part) => waitFor(async () => (await getText(selector)).includes(part), selector + ' => ' + part);
    const dialogClick = (label) => run((text) => {
      const action = [...document.querySelectorAll('#dialog button')].find((button) => button.textContent === text);
      if (!action) throw new Error('Dialog button missing: ' + text);
      action.click();
    }, label);
    const saveEntry = async (action, title) => {
      await click(action);
      await put('#entry-title', title);
      await dialogClick('保存');
      await waitFor(() => run(() => !document.querySelector('dialog').open), 'entry saved');
    };

    await suite.test('single input, offline copy, and no-model guidance', async () => {
      const navigation=await send('Page.navigate',{url});
      assert.equal(navigation.errorText,undefined);
      await waitFor(()=>run(()=>window.xvReady),'interface ready');
      await click('#example');
      assert.match(await run(()=>document.querySelector('#requirement').value),/刷新别丢/);
      assert.equal(await run(()=>document.querySelector('#scenario')===null && document.querySelector('#principles')===null),true);
      const image=await send('Page.captureScreenshot',{format:'png'});
      await fs.writeFile(path.join(proof,'xv-v2-main.png'),Buffer.from(image.data,'base64'));
      await clickPointer('#copy-bridge');
      await awaitText('#toast','已复制');
      assert.match(await run(()=>navigator.clipboard.readText()),/原始需求/);
      await click('#generate');
      await awaitText('#dialog','先配置一个模型');
      await dialogClick('打开模型设置');
      await waitFor(()=>run(()=>!document.querySelector('#model-field').hidden),'settings loaded');
      await click('#ai-enabled');
      await run(()=>document.querySelector('#settings-form').requestSubmit());
      await awaitText('#toast','设置已保存');
    });

    await suite.test('optimized result, grounded learning, natural revision and clipboard', async () => {
      await click('[data-view=generator]');
      await put('#requirement','做一个本地记账工具。刷新别丢数据。<img src=x onerror=alert(1)>');
      await click('#generate');
      await awaitText('#compiled-prompt','测试优化');
      await awaitText('#model-usage','fixture-model');
      await awaitText('#model-usage','输入 12 Token');
      assert.equal(await run(()=>document.querySelector('#compiled-prompt img')===null),true);
      assert.equal(await run(()=>!document.querySelector('#learning-details').open),true);
      await click('#learning-details summary');
      await awaitText('#learning-content','持久化');
      assert.match(await run(()=>document.querySelector('#learning-content .method a').href),/^https:\/\/(github\.com|poteto\.fyi)\//);
      assert.equal(await run(()=>document.querySelectorAll('#learning-content .method').length),1);
      await put('#refine-input','再短一点，保留刷新后的验证');
      await click('#refine-submit');
      await awaitText('#compiled-prompt','精简测试结果');
      await clickPointer('#copy-prompt');
      await awaitText('#toast','已复制');
      assert.match(await run(()=>navigator.clipboard.readText()),/精简测试结果/);
      await saveEntry('#save-favorite','V2 收藏测试');
      await saveEntry('#save-template','V2 模板测试');
    });

    await suite.test('cancels an active task and does not persist that job', async () => {
      await put('#requirement','模拟可取消的慢请求');
      await run(()=>{ const generate=document.querySelector('#generate'); generate.click(); generate.click(); });
      await awaitText('#generation-state','正在接收模型输出');
      await click('#cancel-optimize');
      await awaitText('#generation-state','已取消');
      await click('[data-view=library]');
      await click('[data-kind=history]');
      await awaitText('#library-content','本地记账');
      assert.equal((await getText('#library-content')).includes('慢请求'),false);
    });

    await suite.test('provider profiles keep their own fields after switching and reload', async () => {
      const change = (provider) => run((value) => {
        const field=document.querySelector('#ai-provider');
        field.value=value;
        field.dispatchEvent(new Event('change',{bubbles:true}));
      },provider);
      const save=async()=>{
        await run(()=>{document.querySelector('#toast').textContent='';document.querySelector('#settings-form').requestSubmit();});
        await awaitText('#toast','设置已保存');
      };
      await click('[data-view=settings]');
      await waitFor(()=>run(()=>!document.querySelector('#cli-field').hidden),'active provider loaded');
      await put('#ai-model','codex-fixture');
      await put('#ai-effort','high');
      await save();
      await change('deepseek');
      assert.equal(await run(()=>document.querySelector('#endpoint-field').hidden),true);
      await put('#ai-model','deepseek-fixture');
      await put('#ai-thinking','enabled');
      await put('#ai-effort','low');
      await put('#ai-input-price','1.5');
      await save();
      await change('codex');
      assert.equal(await run(()=>document.querySelector('#ai-model').value),'codex-fixture');
      assert.equal(await run(()=>document.querySelector('#ai-effort').value),'high');
      await save();
      await send('Page.reload');
      await waitFor(()=>run(()=>window.xvReady),'profiles persisted across reload');
      await click('[data-view=settings]');
      await waitFor(()=>run(()=>document.querySelector('#ai-model').value==='codex-fixture'),'reloaded codex profile');
      await change('deepseek');
      assert.equal(await run(()=>document.querySelector('#ai-model').value),'deepseek-fixture');
      assert.equal(await run(()=>document.querySelector('#ai-thinking').value),'enabled');
      assert.equal(await run(()=>document.querySelector('#ai-effort').value),'low');
      assert.equal(await run(()=>document.querySelector('#ai-input-price').value),'1.5');
    });

    await suite.test('knowledge notes, Ctrl+K, backup, and history after reload', async () => {
      await click('[data-view=kb]');
      await put('#kb-query','sharpen');
      await waitFor(()=>run(()=>[...document.querySelectorAll('.kb-card')].some((item)=>item.dataset.id==='sharpen')),'sharpen card');
      await click('.kb-card[data-id=sharpen]');
      await awaitText('.knowledge-detail','Lauren Tan 的英文原文');
      await put('#kb-note','个人笔记测试');
      await clickPointer('#kb-bookmark');
      await run(()=>[...document.querySelectorAll('.knowledge-detail button')].find((item)=>item.textContent.includes('保存笔记')).click());
      await awaitText('#toast','已收藏');
      await click('[data-view=library]');
      await click('[data-kind=bookmarks]');
      await awaitText('#library-content','个人笔记测试');
      await send('Input.dispatchKeyEvent',{type:'keyDown',key:'k',code:'KeyK',modifiers:2,windowsVirtualKeyCode:75});
      await send('Input.dispatchKeyEvent',{type:'keyUp',key:'k',code:'KeyK',modifiers:2,windowsVirtualKeyCode:75});
      await put('#global-query','V2');
      await awaitText('#dialog','V2 收藏测试');
      await dialogClick('关闭');

      await click('[data-view=settings]');
      await click('#export');
      const name=await waitFor(async ()=>(await fs.readdir(temporary)).find((item)=>/Xv-备份.*\.json$/.test(item)),'backup file');
      const backup=JSON.parse(await fs.readFile(path.join(temporary,name),'utf8'));
      assert.ok(backup.entries.some((item)=>item.title==='V2 模板测试'));
      assert.ok(backup.notes.some((item)=>item.note==='个人笔记测试'));
      assert.equal('settings' in backup,false);
      const bad=path.join(temporary,'坏备份.json');
      await fs.writeFile(bad,'{ invalid');
      const {root:{nodeId}}=await send('DOM.getDocument');
      const input=await send('DOM.querySelector',{nodeId,selector:'#backup-file'});
      await send('DOM.setFileInputFiles',{nodeId:input.nodeId,files:[bad]});
      await awaitText('#toast','JSON 已损坏');
      await send('Page.reload');
      await waitFor(()=>run(()=>window.xvReady && !document.querySelector('#view-generator').hidden),'reopened');
      await click('[data-view=library]');
      await awaitText('#library-content','V2 收藏测试');
      await click('[data-kind=history]');
      await awaitText('#library-content .tag','历史');
      await awaitText('#library-content','精简测试结果');
      await run(()=>{
        const record=[...document.querySelectorAll('#library-content .entry')].find((entry)=>
          entry.querySelector('.tag').textContent==='历史' && entry.textContent.includes('精简测试结果'));
        [...record.querySelectorAll('button')].find((item)=>item.textContent==='复用').click();
      });
      try {
        await awaitText('#compiled-prompt','精简测试结果');
      } catch (error) {
        const trace=await run(async ()=>{
          const headers={'X-Xv-Token':document.querySelector('meta[name=xv-token]').content};
          const records=await fetch('/api/library?kind=history',{headers}).then((r)=>r.json());
          const current=records.items.find((item)=>item.body.includes('精简测试结果'));
          const result=current?.draft?.revision_id ? await fetch('/api/revision?id='+current.draft.revision_id,{headers})
            .then((r)=>r.json()) : null;
          const before={view:state.view,current:state.result?.compiled_prompt || null,
            originalId:current?.draft?.revision_id || null, savedPrompt:result?.result?.compiled_prompt || null};
          await useEntry(current);
          return {before,view:state.view,rendered:document.querySelector('#compiled-prompt').textContent,
            statePrompt:state.result?.compiled_prompt || null,title:document.querySelector('#page-title').textContent};
        });
        throw new Error(error.message+' | '+JSON.stringify(trace)+' | toast='+await getText('#toast')+' | rendered='+await getText('#compiled-prompt')+' | '+errors.join('; '));
      }
      assert.deepEqual(errors.filter((value)=>!String(value).includes('409')),[]);
      assert.deepEqual(requests.filter((item)=>/^https?:/.test(item)&&!item.startsWith(origin+'/')),[]);
      console.log('Unexpected page errors: 0; external page requests: 0');
    });
  } finally {
    if (client) {
      await client.send('Browser.close').catch(() => {});
      client.close();
    }
    await stop(browser).catch(() => {});
    await stop(backend?.process).catch(() => {});
    const [resolvedCase, resolvedProof] = await Promise.all([fs.realpath(temporary), fs.realpath(proof)]);
    assert.ok(resolvedCase.startsWith(resolvedProof + path.sep));
    await fs.rm(resolvedCase, {recursive: true, force: true, maxRetries: 10, retryDelay: 250});
  }
});
