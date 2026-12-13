'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const {test} = require('node:test');
const {root, edge, until, connect} = require('./edge_harness.cjs');

const proof = process.env.XV_TARGET_UI_PROOF || path.join(root, 'build', '.proof');

test('Target platform dropdown options, switching, legacy reuse, and Skill invocation', {timeout: 60000}, async () => {
  await fs.mkdir(proof, {recursive: true});
  const folder = await fs.mkdtemp(path.join(proof, 'targets-edge-'));
  const profile = path.join(folder, 'profile');
  const fixture = spawn(
    path.join(root, '.venv', 'Scripts', 'python.exe'),
    ['-B', 'tests/fixture_ui.py', '--data-dir', path.join(folder, 'data')],
    {cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']},
  );
  let stdout = '', browser, client;
  fixture.stdout.on('data', (chunk) => { stdout += chunk; });
  fixture.stderr.on('data', (chunk) => process.stderr.write(chunk));
  try {
    const app = await until(
      () => stdout.trim().match(/^http:\/\/127\.0\.0\.1:\d+\/app\/[^/]+\/$/m)?.[0],
      'fixture server URL',
    );
    await fs.mkdir(profile);
    browser = spawn(
      edge,
      [
        '--headless=new', '--disable-gpu', '--disable-background-networking',
        '--disable-component-update', '--no-first-run', '--disable-extensions',
        '--disable-sync', '--no-proxy-server',
        '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
        '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank',
      ],
      {windowsHide: true, stdio: 'ignore'},
    );
    client = await connect(profile);
    const {send, run} = client;
    await send('Emulation.setDeviceMetricsOverride', {width: 1280, height: 970, deviceScaleFactor: 1, mobile: false});
    await send('Page.navigate', {url: app});
    await until(() => run(() => window.xvReady), 'Xv ready');

    // 1. Verify exact 4 options and order in native <select> and visible glass dropdown.
    const nativeOptions = await run(() => Array.from(document.querySelector('#tool').options, (o) => [o.value, o.label]));
    assert.deepEqual(nativeOptions, [
      ['generic', '通用助手'],
      ['codex', 'Codex'],
      ['antigravity', 'Antigravity'],
      ['google_flow', 'Google Flow'],
    ]);
    assert.equal(await run(() => document.querySelector('#tool').value), 'generic');
    assert.equal(await run(() => document.querySelector('[aria-controls="tool-glass-list"]').textContent.trim()), '通用助手');

    await run(() => document.querySelector('[aria-controls="tool-glass-list"]').click());
    const visibleOptions = await until(() => run(() => {
      const items = [...document.querySelectorAll('#tool-glass-list [role=option]')];
      return items.length ? items.map((el) => el.textContent.trim()) : null;
    }), 'glass dropdown options');
    assert.deepEqual(visibleOptions, ['通用助手', 'Codex', 'Antigravity', 'Google Flow']);
    assert.ok(!visibleOptions.some((label) => /GPT|ChatGPT|Gemini/i.test(label)));

    // 2. Switch target platforms and verify Google Flow strategy option visibility.
    await run(() => {
      const el = [...document.querySelectorAll('#tool-glass-list [role=option]')].find((o) => o.textContent.includes('Google Flow'));
      el.click();
    });
    assert.equal(await run(() => document.querySelector('#tool').value), 'google_flow');
    assert.equal(await run(() => document.querySelector('#flow-strategy-option').hidden), false);

    // Enable Codex fixture model and run optimization with Google Flow Skills.
    await run(async () => {
      const token = document.querySelector('meta[name="xv-token"]').content;
      const res = await fetch('/api/settings', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Xv-Token': token},
        body: JSON.stringify({provider: 'codex', enabled: true, model: ''}),
      });
      if (!res.ok) throw new Error('settings failed: ' + res.status);
    });
    await run(() => {
      document.querySelector('#requirement').value = '画一张雨夜车窗桌面壁纸，左侧留白';
      document.querySelector('#include-strategy').checked = true;
      document.querySelector('#generate').click();
    });
    await until(() => run(() => document.querySelector('#compiled-prompt').textContent.includes('芙宁娜')), 'compiled output');
    const skillInfo = await run(() => {
      document.querySelector('#learning-details-toggle').click();
      return document.querySelector('#learning-details').textContent;
    });
    assert.ok(skillInfo.includes('google-flow-image'), 'expected google-flow-image skill trace');

    // 3. Legacy saved entries with target='gpt' and target='gemini' must fall back to 'generic' cleanly.
    for (const legacy of ['gpt', 'gemini']) {
      await run(async (target) => {
        const token = document.querySelector('meta[name="xv-token"]').content;
        const res = await fetch('/api/save', {
          method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-Xv-Token': token},
          body: JSON.stringify({
            kind: 'favorite',
            title: '旧版收藏-' + target,
            body: '旧版提示词正文 ' + target,
            draft: {requirement: '旧版需求 ' + target, target},
          }),
        });
        if (!res.ok) throw new Error('save failed: ' + res.status);
      }, legacy);

      await run(() => document.querySelector('[data-view=library]').click());
      await until(() => run((t) => {
        const card = [...document.querySelectorAll('#library-content .entry')].find((el) => el.textContent.includes('旧版收藏-' + t));
        if (!card) return false;
        const reuse = [...card.querySelectorAll('button')].find((b) => b.textContent.trim() === '复用');
        if (!reuse) return false;
        reuse.click();
        return true;
      }, legacy), 'reuse legacy ' + legacy);

      await until(() => run((t) => document.querySelector('#requirement').value === '旧版需求 ' + t, legacy), 'requirement loaded');
      assert.equal(await run(() => document.querySelector('#tool').value), 'generic');
      assert.equal(await run(() => document.querySelector('[aria-controls="tool-glass-list"]').textContent.trim()), '通用助手');
      assert.equal(await run(() => document.querySelector('#flow-strategy-option').hidden), true);
    }

    // 4. Verify Model Settings still keeps Google Gemini API provider intact.
    await run(() => document.querySelector('[data-view=settings]').click());
    const aiProviders = await run(() => Array.from(document.querySelector('#ai-provider').options, (o) => o.value));
    assert.ok(aiProviders.includes('gemini'), 'Gemini model API provider must remain available');
  } finally {
    client?.close();
    browser?.kill();
    fixture.kill();
    await fs.rm(folder, {recursive: true, force: true}).catch(() => {});
  }
});
