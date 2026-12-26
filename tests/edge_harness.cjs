'use strict';

const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs/promises');
const path = require('node:path');
const {setTimeout: pause} = require('node:timers/promises');

const root = path.resolve(__dirname, '..');
const edge = process.env.XV_EDGE || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';

async function until(probe, description, timeout = 7000, interval = 25) {
  const end = Date.now() + timeout;
  do {
    const value = await probe();
    if (value) return value;
    await pause(interval);
  } while (Date.now() < end);
  throw new Error('Timed out: ' + description);
}

async function connect(profile, {commandTimeout = 10000} = {}) {
  const port = await until(async () => {
    try {
      return (await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split(/\r?\n/)[0];
    } catch {
      return '';
    }
  }, 'Edge debugging port', 10000);
  const pages = await fetch('http://127.0.0.1:' + port + '/json/list').then((r) => r.json());
  const ws = new WebSocket(pages.find((page) => page.type === 'page').webSocketDebuggerUrl);
  await once(ws, 'open', {signal: AbortSignal.timeout(5000)});
  let id = 0;
  const pending = new Map();
  const events = new Map();
  ws.addEventListener('message', ({data}) => {
    const msg = JSON.parse(data);
    if (msg.method) events.get(msg.method)?.(msg.params);
    const item = pending.get(msg.id);
    if (!item) return;
    pending.delete(msg.id);
    clearTimeout(item.timer);
    if (msg.error) item.reject(new Error(JSON.stringify(msg.error)));
    else item.resolve(msg.result);
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const request = ++id;
    const timer = setTimeout(() => {
      pending.delete(request);
      reject(new Error(method + ' timed out'));
    }, commandTimeout);
    pending.set(request, {timer, resolve, reject});
    ws.send(JSON.stringify({id: request, method, params}));
  });
  const run = async (fn, ...args) => {
    const {result, exceptionDetails} = await send('Runtime.evaluate', {
      expression: '(' + fn.toString() + ')(...' + JSON.stringify(args) + ')',
      awaitPromise: true,
      returnByValue: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  };
  return {
    send,
    run,
    on: (name, handler) => events.set(name, handler),
    close: () => ws.close(),
  };
}

function launchEdge(profile, extraArgs = []) {
  return spawn(edge, [
    '--headless=new', '--disable-gpu', '--disable-background-networking',
    '--disable-component-update', '--no-first-run', '--disable-extensions',
    '--disable-sync', '--no-proxy-server',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
    '--remote-debugging-port=0', '--user-data-dir=' + profile, ...extraArgs, 'about:blank',
  ], {windowsHide: true, stdio: 'ignore'});
}

async function stopProcess(proc) {
  if (!proc || proc.exitCode !== null || proc.killed) return;
  const stopped = once(proc, 'exit', {signal: AbortSignal.timeout(4500)});
  proc.kill();
  await stopped;
}

async function expectedCatalog(run) {
  const count = await run(async () => {
    const token = document.querySelector('meta[name=xv-token]').content;
    const res = await fetch('/api/skills', {headers: {'X-Xv-Token': token}});
    return (await res.json()).skills.filter(skill => skill.enabled).length;
  });
  if (!count) throw new Error('Missing fixture skills');
  return 'Agent 可从 ' + count + ' 项 Skill';
}

module.exports = {expectedCatalog, root, edge, once, pause, until, connect, launchEdge, stopProcess};
