'use strict';

const $ = (query, root = document) => root.querySelector(query);
const $$ = (query, root = document) => [...root.querySelectorAll(query)];
const token = $('meta[name="xv-token"]').content;
const dialog = $('#dialog');
const state = {view: "generator", result: null, selectedKb: null, kbOffset: 0,
  libraryKind: "favorite", offset: 0, kbRequest: 0, libraryRequest: 0, settings: {}, targets: {}, activeOptimization: null, optimizeEpoch: 0, learningDetailsOpen: false};
const pages = {
  generator: ["工作台","智能优化","随意写一句需求。AI 会理解你的目标、选用相关方法，再给一份可以直接复制的提示词。"],
  kb: ["学习","知识库","查阅可溯源的 pstack 原文、中文教学说明和网站资料索引。"],
  library: ["个人空间","我的收藏与历史","搜索、编辑和复用保存下来的提示词。"],
  settings: ["个人空间","模型设置与备份","切换模型，管理本地数据。"]
};
const typeLabels = {favorite: '收藏', template: '自定义模板', history: '历史'};

function el(tag, attrs = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') element.className = value;
    else if (key === 'value') element.value = value;
    else element.setAttribute(key, value);
  }
  element.append(...children.flat(Infinity).filter((child) => child != null));
  return element;
}

function button(label, action, style = 'secondary') {
  const value = el('button', {type: 'button', class: style}, label);
  value.addEventListener('click', () => safe(action));
  return value;
}

function safe(fn) {
  return Promise.resolve().then(fn).catch((error) => toast(error.message || '操作未完成，请重试。'));
}

async function api(path, body, signal) {
  const options = {signal, headers: {'X-Xv-Token': token}, cache: 'no-store'};
  if (body !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/' + path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '请求未完成。');
  return data;
}


const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
const listAnimations = new WeakMap();
const tabMotion = new Map();

function cancelBatch(scope) {
  for (const animation of listAnimations.get(scope) || []) animation.cancel();
  if (scope) listAnimations.delete(scope);
}

function stagger(scope, elements, positions) {
  cancelBatch(scope);
  const cards = elements.slice(0, 12);
  const origins = cards.map((card) => [positions?.get(card.dataset.entry), card.getBoundingClientRect()]);
  listAnimations.set(scope, cards.map((card, index) => {
    if (reducedMotion.matches) {
      return card.animate([{opacity:0},{opacity:1}], {duration:150,easing:'ease-out'});
    }
    const [before, after] = origins[index];
    const travel = before ? [before.x-after.x, before.y-after.y] : [0,6];
    const frames = [{opacity:before ? 1 : 0,transform:'translate('+travel[0]+'px,'+travel[1]+'px)'},
      {opacity:1,transform:'none'}];
    const lesson = scope.id === 'learning-content';
    if (lesson) {
      frames[0].filter = 'blur(2px)';
      frames[1].filter = 'none';
    }
    return card.animate(frames,{duration:lesson ? 300 : 260,delay:before ? 0 : index*27,
      easing:'cubic-bezier(.22,1,.36,1)',fill:'backwards'});
  }));
}

async function dismissEntry(card) {
  const siblings = $$('.entry[data-entry]', $('#library-content'));
  if (!siblings.includes(card)) return;
  const positions = new Map(siblings.map((entry) => [entry.dataset.entry,entry.getBoundingClientRect()]));
  card.inert = true;
  const opacity = getComputedStyle(card).opacity;
  const fade = card.animate([{opacity},{opacity:0}], {duration:150,easing:'ease-out',fill:'forwards'});
  await fade.finished.catch(()=>{});
  return positions;
}

// Advance position and velocity together so retargeting keeps the current motion.
function springStep(value, speed, target, seconds, omega, damping) {
  const rate = omega*damping;
  const frequency = omega*Math.sqrt(1-damping*damping);
  const offset = value-target;
  const a = Math.cos(frequency*seconds), b = Math.sin(frequency*seconds);
  const tail = Math.exp(-rate*seconds);
  const initial = (speed+rate*offset)/frequency;
  return [target+tail*(offset*a+initial*b),
    tail*((initial*frequency-rate*offset)*a-(offset*frequency+rate*initial)*b)];
}

function setupTabs(rail, selected) {
  const indicator = $('.tab-indicator',rail);
  let position, target, frame = 0, lastTime = 0, size = '';
  let velocity = [0,0,0,0];

  function paint() {
    const [x,y,width,height] = position;
    const stretch = Math.min(.04, Math.abs(velocity[0])*.000045);
    Object.assign(indicator.style,{width:Math.max(0,width)+'px',height:Math.max(0,height)+'px',
      transform:'translate('+x+'px,'+y+'px) scaleX('+(1+stretch)+')'});
  }

  function tick(now) {
    const dt = Math.min((now-lastTime)/1000,.05);
    lastTime = now;
    const next = position.map((value,index)=>springStep(value,velocity[index],target[index],dt,14,.75));
    position = next.map(([value])=>value);
    velocity = next.map(([,speed])=>speed);
    if (position.every((value,index)=>Math.abs(value-target[index])<.15 && Math.abs(velocity[index])<1)) {
      position = target.slice();
      velocity = [0,0,0,0];
      frame = 0;
    } else {
      frame = requestAnimationFrame(tick);
    }
    paint();
  }

  function update(immediate = false) {
    const active = $(selected,rail);
    if (!rail.clientWidth || !active || !active.offsetWidth) return;
    const next = [active.offsetLeft,active.offsetTop,active.offsetWidth,active.offsetHeight];
    if (!immediate && target?.every((value,index)=>value===next[index])) return;
    target = next;
    rail.classList.add('has-motion-indicator');
    if (!position || immediate || reducedMotion.matches) {
      cancelAnimationFrame(frame);
      frame = 0;
      position = target.slice();
      velocity = [0,0,0,0];
      paint();
    } else if (!frame) {
      lastTime = performance.now();
      frame = requestAnimationFrame(tick);
    }
  }

  const resize = new ResizeObserver(()=>{
    const next = rail.clientWidth+'x'+rail.clientHeight;
    if (next!==size) {
      size = next;
      update(true);
    }
  });
  resize.observe(rail);
  tabMotion.set(rail,{update});
  update(true);
}

const pressable = 'button:is(.primary,.secondary,.quiet,.search-button,.kb-card,.glass-field-button,.glass-model-arrow):not(:disabled)';
const switches = '#ai-enabled,#kb-bookmark,#learning-details-toggle';
const pressHighlights = new WeakMap();

function makeHighlight(control, event) {
  if (reducedMotion.matches || control.closest('dialog')) return;
  const surface = control.id==='generate' ? $('.generate-core',control) : control;
  const box = surface.getBoundingClientRect();
  const x = event.type==='pointerdown' ? Math.max(0,Math.min(box.width,event.clientX-box.left)) : box.width/2;
  const y = event.type==='pointerdown' ? Math.max(0,Math.min(box.height,event.clientY-box.top)) : box.height/2;
  const highlights = pressHighlights.get(surface) || new Set();
  if (highlights.size===3) {
    const first = highlights.values().next().value;
    first.getAnimations()[0]?.cancel();
    first.remove();
    highlights.delete(first);
  }
  const spot = el('span',{class:'press-highlight','aria-hidden':'true'});
  spot.style.setProperty('--press-x',x+'px');
  spot.style.setProperty('--press-y',y+'px');
  surface.append(spot);
  highlights.add(spot);
  pressHighlights.set(surface,highlights);
  spot.animate([{opacity:0},{opacity:.78,offset:.14},{opacity:.54,offset:.54},{opacity:0}],{duration:440})
    .finished.catch(()=>{}).then(()=>{spot.remove(); highlights.delete(spot);});
}

function installPressMotion() {
  const held = new Map();

  function press(event, key) {
    const control = event.target.closest(pressable);
    if (!control || held.has(key)) return;
    held.set(key,control);
    control.classList.add('is-pressed');
    makeHighlight(control,event);
  }

  function release(key) {
    const control = held.get(key);
    held.delete(key);
    if (control && ![...held.values()].includes(control)) control.classList.remove('is-pressed');
  }

  document.addEventListener('pointerdown',event=>{if (event.button===0) press(event,event.pointerId);});
  for (const kind of ['pointerup','pointercancel']) window.addEventListener(kind,event=>release(event.pointerId));
  document.addEventListener('keydown',event=>{
    if (!event.repeat && (event.key===' ' || event.key==='Enter')) press(event,event.key);
  });
  window.addEventListener('keyup',event=>release(event.key));
  window.addEventListener('blur',()=>{for (const key of held.keys()) release(key);});
}

const switchMotion = new WeakMap();
function swingSwitch(control) {
  if (reducedMotion.matches) return;
  const current = getComputedStyle(control).getPropertyValue('--switch-lens').trim() || '0';
  switchMotion.get(control)?.cancel();
  switchMotion.set(control,control.animate([
    {'--switch-lens':current},{'--switch-lens':'1',offset:.24},{'--switch-lens':'.72',offset:.62},{'--switch-lens':'0'}
  ], {duration:470,easing:'ease-out'}));
}

let fold;
function updateLearningDetails(animate = false) {
  const disclosure = $('#learning-details');
  const toggle = $('#learning-details-toggle');
  const content = $('#learning-content');
  const visible = Boolean(state.result && content.children.length);
  const open = visible && state.learningDetailsOpen;
  const from = disclosure.open ? content.getBoundingClientRect().height : 0;
  const opacity = disclosure.open ? getComputedStyle(content).opacity : '0';
  fold?.cancel();
  fold = null;
  toggle.checked = state.learningDetailsOpen;
  toggle.setAttribute('aria-expanded',String(open));
  content.inert = !open;
  disclosure.hidden = !visible;
  cancelBatch(content);

  function finish() {
    disclosure.open = open;
    content.classList.remove('is-folding');
  }
  if (!visible || !animate || (!open && !from)) {
    finish();
    return;
  }

  disclosure.open = true;
  const end = open ? content.getBoundingClientRect().height : 0;
  const frames = reducedMotion.matches ? [{opacity},{opacity:open ? 1 : 0}] :
    [{height:from+'px',opacity},{height:end+'px',opacity:open ? 1 : 0}];
  content.classList.add('is-folding');
  fold = content.animate(frames,{duration:reducedMotion.matches ? 150 : 450,
    easing:reducedMotion.matches ? 'ease-out' : 'cubic-bezier(.645,.045,.355,1)'});
  const animation = fold;
  if (open) stagger(content,$$('.lesson',content));
  animation.finished.then(()=>{
    if (fold===animation) {
      fold = null;
      finish();
    }
  }).catch(()=>{});
}

function selectLearningDetails(on) {
  const wasOpen = state.learningDetailsOpen;
  state.learningDetailsOpen = on;
  updateLearningDetails(true);
  if (wasOpen && !on) cancelActiveOptimization({fromLearningDetails:true});
}

let dialogCloseTimer, dialogResume;
function closeDialog() {
  if (!dialog.open || dialog.classList.contains('is-leaving')) return;
  const visual = getComputedStyle(dialog);
  dialog.style.setProperty('--dialog-from-transform',visual.transform);
  dialog.style.setProperty('--dialog-from-opacity',visual.opacity);
  dialogResume?.cancel();
  dialog.classList.remove('is-reopening');
  dialog.classList.add('is-leaving');
  dialogCloseTimer = setTimeout(()=>{
    dialog.close();
    dialog.classList.remove('is-leaving');
  },150);
}

function installMotion() {
  setupTabs($('#navigation'),'[aria-current=page]');
  setupTabs($('#library-tabs'),'[aria-pressed=true]');
  installPressMotion();
  document.addEventListener('change',event=>{if (event.target.matches(switches)) swingSwitch(event.target);});
  const toggle = $('#learning-details-toggle');
  toggle.addEventListener('change',()=>selectLearningDetails(toggle.checked));
  $('#learning-details > summary').addEventListener('click',event=>{
    if (event.target.closest('label')) return;
    event.preventDefault();
    selectLearningDetails(!state.learningDetailsOpen);
    swingSwitch(toggle);
  });
  dialog.addEventListener('cancel',event=>{
    event.preventDefault();
    closeDialog();
  });
  reducedMotion.addEventListener('change',()=>{
    for (const controller of tabMotion.values()) controller.update(true);
    updateLearningDetails();
    if (reducedMotion.matches) {
      const detail = $('#kb-content .knowledge-detail');
      for (const scope of [$('#kb-content'),detail,detail?.parentElement,$('#library-content'),$('#dialog-content .stack')]) {
        cancelBatch(scope);
      }
      for (const control of $$(switches)) switchMotion.get(control)?.cancel();
      for (const spot of $$('.press-highlight')) for (const animation of spot.getAnimations()) animation.cancel();
    }
  });
}

let toastTimer, toastExitTimer;
function toast(message) {
  const notification = $('#toast');
  notification.textContent = message;
  clearTimeout(toastExitTimer);
  notification.classList.remove('is-visible', 'is-leaving');
  // Restart the entrance even when two notices arrive before the first expires.
  void notification.offsetWidth;
  notification.classList.add('is-visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    notification.classList.add('is-leaving');
    toastExitTimer = setTimeout(() => {
      notification.textContent = '';
      notification.classList.remove('is-visible', 'is-leaving');
    }, 150);
  }, 3800);
}

async function copy(value) {
  if (!value) return;
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    const focus = document.activeElement;
    const temp = el('textarea', {class: 'clipboard-proxy', 'aria-hidden': 'true'});
    temp.value = value;
    document.body.append(temp);
    temp.select();
    const success = document.execCommand('copy');
    temp.remove();
    focus?.focus();
    if (!success) throw new Error('无法访问剪贴板，请选中文字手动复制。');
  }
  toast('已复制到剪贴板');
}

function empty(title, description = '') {
  return el('div', {class: 'empty'}, el('h3', {}, title), description && el('p', {}, description));
}

function setPressed(buttons, current, field) {
  for (const control of buttons) control.setAttribute('aria-pressed', String(control.dataset[field] === current));
}

function show(view) {
  activeDropdown?.close(true);
  closingDropdown?.close(true);
  state.view = view;
  for (const panel of $$('[data-panel]')) panel.hidden = panel.id !== 'view-' + view;
  for (const control of $$('[data-view]')) {
    if (control.dataset.view === view) control.setAttribute('aria-current', 'page');
    else control.removeAttribute('aria-current');
  }
  tabMotion.get($('#navigation'))?.update();
  const [area, title, description] = pages[view];
  $('#area-name').textContent = area;
  $('#page-title').textContent = title;
  $('#page-description').textContent = description;
  if (view === 'generator') renderOutput();
  if (view === 'kb') {
    tabMotion.get($('#kb-tabs'))?.update();
    safe(()=>setKnowledgeView(kbView));
  }
  if (view === 'generator') tabMotion.get($('#intensity-tabs'))?.update();
  if (view === 'library') safe(() => renderLibrary());
  if (view === 'settings') {
    if (!formProvider) applySettings(state.settings);
    safe(loadSettings);
  }
}

function requirement() {
  const value = $('#requirement').value.trim();
  if (!value) throw new Error('请先用自己的话填一句需求。');
  return value;
}

async function compileStream(body, onEvent, signal) {
  const response = await fetch('/api/compile/stream', {
    method:'POST', cache:'no-store', signal,
    headers:{'X-Xv-Token':token,'Content-Type':'application/json'},
    body:JSON.stringify(body)
  });
  if (!response.ok) throw new Error((await response.json()).error || '请求未完成。');
  const reader=response.body.getReader();
  const decoder=new TextDecoder();
  let buffer='', result=null;
  try {
    for (;;) {
      const {done,value}=await reader.read();
      buffer+=decoder.decode(value,{stream:!done});
      let split;
      while ((split=buffer.indexOf('\n\n'))>=0) {
        const chunk=buffer.slice(0,split);
        buffer=buffer.slice(split+2);
        if (!chunk.startsWith('data: ')) continue;
        const event=JSON.parse(chunk.slice(6));
        if (event.type==='error') throw new Error(event.error);
        if (event.type==='result') result=event.value;
        else onEvent(event);
      }
      if (done) break;
    }
  } finally {
    await reader.cancel().catch(()=>{});
  }
  if (!result) throw new Error('模型连接已断开。');
  return result;
}

function destination(config) {
  return {provider: config.provider, endpoint: config.endpoint || '', model: config.model || '',config_version:config.config_version};
}

function modelName(config) {
  const name = {codex:'本机官方 Codex CLI',antigravity:'本机官方 Antigravity CLI',deepseek:'DeepSeek 官方 API',openai:'OpenAI 兼容 API',gemini:'Gemini API',claude:'Claude API',ollama:'本机 Ollama'}[config.provider];
  return [name, config.model, config.endpoint].filter(Boolean).join(' · ');
}

function status(force = false) {
  const message = $('#generation-state');
  if (!force && (state.activeOptimization || message.textContent==='已取消当前生成')) return;
  const value = state.settings;
  message.textContent = value.enabled
    ? '点击优化会将需求和相关方法发送至 ' + modelName(value)
    : '尚未配置模型。可以复制元提示词，到常用的 AI 工具中优化。';
}


const optimizeChecks = {
  allow_methods:'#allow-methods',local_first:'#local-first',auto_match_skills:'#auto-match-skills',preserve_intent:'#preserve-intent',
  low_cost_first:'#low-cost-first',include_strategy:'#include-strategy'
};
let skillPreviewTimer, skillPreviewRequest, skillRenderVersion = 0;
let skillUpdate = null, kbView = 'knowledge';

function normalizeTarget(value) {
  const targets = state.targets || {};
  if (typeof value === 'string' && Object.prototype.hasOwnProperty.call(targets, value)) return value;
  return Object.prototype.hasOwnProperty.call(targets, 'generic') ? 'generic' : (Object.keys(targets)[0] || 'generic');
}

function currentTarget() {
  const select = $('#tool');
  const resolved = normalizeTarget(select?.value);
  if (select && select.value !== resolved) select.value = resolved;
  return resolved;
}

function optimizationOptions() {
  if (!$('#task-domain')) return {};
  const options = {domain:$('#task-domain').value,
    intensity:$('#intensity-tabs [aria-pressed=true]').dataset.intensity};
  for (const [key, selector] of Object.entries(optimizeChecks)) options[key] = $(selector).checked;
  options.include_strategy &&= currentTarget() === 'google_flow';
  return options;
}

function setOptimizationOptions(options) {
  if (!$('#task-domain')) return;
  $('#task-domain').value = options?.domain || 'auto';
  setPressed($$('[data-intensity]'), options?.intensity || 'standard', 'intensity');
  tabMotion.get($('#intensity-tabs'))?.update();
  for (const [key, selector] of Object.entries(optimizeChecks)) {
    $(selector).checked = options?.[key] ?? (!['include_strategy','local_first','allow_methods'].includes(key));
  }
  queueSkillPreview();
}

$('#requirement')?.addEventListener('input',queueSkillPreview);
$('#tools-disabled')?.addEventListener('change',queueSkillPreview);
function queueSkillPreview() {
  if (!$('#task-domain')) return;
  clearTimeout(skillPreviewTimer);
  skillPreviewRequest?.abort();
  $('#flow-strategy-option').hidden = currentTarget() !== 'google_flow';
  const preview = $('#skill-preview-list');
  const notice = $('#skill-preview-notice');
  notice.hidden = true;
  const options = optimizationOptions();
  const provider = state.settings?.provider;
  const direct = $('#tools-disabled');
  const automatic = provider==='antigravity';
  $('#direct-mode').hidden = !provider || provider==='codex' || automatic;
  if ($('#direct-mode').hidden) direct.checked=false;
  $('#methods-option').hidden = automatic || direct.checked || options.local_first;
  $('#local-first').disabled = automatic || direct.checked;
  if (automatic || direct.checked || !options.auto_match_skills) {
    preview.textContent = automatic ? 'Antigravity 仅支持无工具优化，无法读取知识库与 Skills。' :
      direct.checked ? '无工具模式' : '通用优化 · 不使用 Skill';
    return;
  }
  const request = new AbortController();
  skillPreviewRequest = request;
  skillPreviewTimer = setTimeout(async () => {
    try {
      const data = await api('skills/preview',{requirement:$('#requirement').value,target:currentTarget(),...options},request.signal);
      if (request.signal.aborted) return;
      preview.textContent = data.notice;
      const sem = data.semantic;
      if (sem?.state) {
        const labels = {idle:'已安装 BGE-M3 · 输入需求后加载',ready:'BGE-M3 · 本地语义检索',missing:'未安装模型包 · 使用基础调度',
          failed:'模型校验或加载失败 · 已回退至基础调度',building:'正在建立本地语义索引，当前使用基础调度'};
        const names = sem.candidates.slice(0,3).map(row=>row.name);
        notice.textContent = (labels[sem.state] || '准备语义模型') +
          (names.length ? ' · 相似候选（未调用） '+names.join('、') : '');
        notice.hidden = false;
        if (['missing','failed'].includes(sem.state)) {
          notice.append(' ',button('安装 BGE-M3',async()=>{
            if (!confirm('从 Hugging Face 下载约 586 MB 的 BGE-M3 INT8 模型并校验？只下载模型，不上传需求或 Skill。')) return;
            await api('skills/install-model',{confirmed:true});
            queueSkillPreview();
          },'quiet'));
        }
        if (sem.state==='downloading') notice.textContent='正在下载 BGE-M3 · '+sem.progress+'%';
        if (['building','loading','downloading'].includes(sem.state)) skillPreviewTimer=setTimeout(queueSkillPreview,1200);
      }
    } catch {
      if (!request.signal.aborted) preview.textContent = '暂时无法读取 Skills 状态';
    }
  },180);
}

function setKnowledgeView(view) {
  kbView = view;
  setPressed($$('[data-kb-view]'),view,'kbView');
  $('#kb-main').hidden = view !== 'knowledge';
  $('#preferences-view').hidden = view !== 'preferences';
  $('#skills-view').hidden = view !== 'skills';
  tabMotion.get($('#kb-tabs'))?.update();
  if (view === 'preferences') return renderPreferences();
  return view === 'skills' ? renderSkills() : renderKb();
}

function paintPreferences(data) {
  $('#preferences-enabled').checked=data.enabled;
  const rows=data.items.map(item=>{
    const toggle=el('input',{type:'checkbox',role:'switch','aria-label':'启用 '+item.title});
    toggle.checked=item.enabled;
    toggle.addEventListener('change',()=>safe(()=>changePreference({action:'toggle',id:item.id,enabled:toggle.checked})));
    return el('article',{class:'panel skill-row'},
      el('div',{class:'section-heading'},el('h3',{},item.title),el('label',{class:'check-row'},toggle,'启用')),
      el('p',{},item.description),item.scope ? el('small',{},item.scope) : null,
      el('div',{class:'actions'},button('编辑',()=>editPreference(item)),
        button('删除',()=>confirmDialog('删除审美偏好','确认删除「'+item.title+'」？','确认删除',
          ()=>changePreference({action:'delete',id:item.id})),'quiet')));
  });
  $('#preference-list').replaceChildren(...(rows.length ? rows : [empty('尚未保存审美偏好')]));
}

async function renderPreferences() {
  paintPreferences(await api('preferences'));
}

async function changePreference(change) {
  try {
    paintPreferences(await api('preferences',{...change,confirmed:true}));
  } catch (error) {
    await renderPreferences();
    throw error;
  }
}

function editPreference(item={}) {
  const title=el('input',{id:'pref-title',maxlength:60,value:item.title || ''});
  const description=el('textarea',{id:'pref-description',maxlength:500,rows:4,value:item.description || ''});
  const scope=el('input',{id:'pref-scope',maxlength:140,value:item.scope || '',placeholder:'例如：静物插画'});
  openDialog(item.id?'编辑偏好':'新增偏好',el('div',{class:'stack'},
    el('label',{},'标题',title),el('label',{},'具体偏好',description),el('label',{},'适用风格或场景（可选）',scope),
    button('保存偏好',async()=>{
      await changePreference({action:'save',id:item.id,title:title.value,description:description.value,
        scope:scope.value,enabled:item.enabled ?? true});
      closeDialog();
    },'primary')));
  title.focus();
}

const safetyLabels = {low:'低风险',medium:'需检查',high:'高风险'};
const findingLabels = {script:'脚本或可执行文件',shell:'Shell 特征',network:'联网特征',
  prompt_injection:'可能的提示注入',data_exfiltration:'可能的数据外传',license_missing:'未声明许可'};
const skillSources = {builtin:'内置',local:'本地导入',github:'GitHub'};

function skillReport(skill) {
  const {safety} = skill;
  return el('div',{class:'skill-report stack'},
    el('p',{},skill.description),
    el('p',{},safetyLabels[safety.risk]+' · '+safety.files+' 个文件 · '+safety.bytes.toLocaleString()+' 字节'),
    el('p',{},'元数据检查通过 · 许可 '+(safety.license || '未声明')),
    ...['compatibility','allowed-tools'].filter(key=>skill[key]).map(key=>el('p',{},key+' · '+skill[key])),
    skill.url ? el('p',{class:'text-muted'},skill.url) : null,
    safety.findings.length ? listItems(safety.findings.map(item=>(findingLabels[item.kind] || item.kind)+' · '+item.file)) : null,
    skill.references.length ? el('details',{},el('summary',{},'参考文档'),listItems(skill.references)) : null,
    skill.scripts.length ? el('details',{},el('summary',{},'静态脚本清单'),listItems(skill.scripts)) : null);
}

async function showSkill(id) {
  const skill = await api('skills/detail?'+new URLSearchParams({id}));
  openDialog(skill.name,skillReport(skill),el('pre',{class:'snippet'},skill.body));
}

async function githubStep(title, request, next) {
  const pending=el('p',{role:'status'},'正在读取 GitHub 公开内容，请稍候…');
  openDialog(title,pending);
  try {
    const response=await request();
    if (pending.isConnected && dialog.open && !dialog.classList.contains('is-leaving')) return next(response);
  } catch(error) {
    if (pending.isConnected) pending.replaceWith(el('p',{role:'alert'},error.message),
      button('重试',()=>githubStep(title,request,next)),button('重新查找',()=>askGithubSkill()));
  }
}

async function reviewSkill(payload, update = false) {
  const request=()=>api(update?'skills/update':'skills/preflight',payload);
  const github=payload.repo || (update && !payload.files);
  function display(review) {
    const item=review.skill;
    const syncing=github && update;
    if (syncing && review.unchanged) {
      openDialog('已是最新版本',el('p',{},item.name+' 的文件没有变化。'),skillReport(item));
      return;
    }
    openDialog(syncing?'预览 GitHub 更新':'Skill 导入安全检查',
      ...(review.replaces_existing && !syncing ? [el('p',{},'导入将更新现有同名 Skill。')] : []),
      github ? el('h3',{},item.name) : null,
      github ? el('p',{},item.repo+' · '+item.ref+' · '+item.path) : null,
      github ? el('p',{class:'text-muted'},'提交 '+item.commit.slice(0,10)+' · 内容指纹 '+
        (review.previous?review.previous.slice(0,10)+' → ':'')+item.sha256.slice(0,10)) : null,
      skillReport(item),
      github ? el('details',{},el('summary',{},'查看 SKILL.md 正文（前 12000 字）'),
        el('p',{class:'skill-copy'},review.preview)) : null,
      el('p',{class:'text-muted'}, item.safety.risk==='low'
        ? 'Skill 内容仅作为提示词优化参考。'
        : '此包包含需要核对的内容。新风险内容导入后默认禁用，请检查后再启用。'),
      button(syncing?'确认更新':'确认导入',async ()=>{
        const saved = await api('skills/import',{review_id:review.review_id,confirmed:true});
        closeDialog();
        await renderSkills();
        queueSkillPreview();
        toast((syncing?'已更新':'已导入')+(saved.enabled?' Skill':'，当前未启用'));
      },'primary'));
  }
  if (github) return githubStep(update?'检查更新':'下载并预检',request,display);
  display(await request());
}

function askGithubSkill(initial='',branch='') {
  const query=el('input',{id:'github-query',type:'text',maxlength:'1000',value:initial,placeholder:'项目名、作者/项目名或 GitHub 链接'});
  const ref=el('input',{type:'text',maxlength:'200',value:branch,placeholder:'默认分支'});
  const back=()=>askGithubSkill(query.value,ref.value);
  function choose(project) {
    return githubStep('查找 SKILL.md',()=>api('skills/github/paths',{...project,confirmed:true}),data=>{
      const list=el('div',{class:'stack'});
      const filter=el('input',{type:'search',placeholder:'筛选技能路径'});
      function render(){
        const matches=data.paths.filter(path=>path.toLowerCase().includes(filter.value.trim().toLowerCase()));
        list.replaceChildren(...matches.slice(0,100).map(path=>button(path,()=>
          reviewSkill({repo:data.repo,ref:data.ref,path,confirmed:true}))));
        if (matches.length>100) list.append(el('p',{},'仅显示前 100 项，请筛选路径。'));
        if (!matches.length) list.append(el('p',{},'未找到匹配的路径。'));
      }
      filter.addEventListener('input',render);
      render();
      openDialog('选择要导入的技能',el('p',{},data.repo+' · '+data.ref+' · '+data.paths.length+' 项'),
        el('p',{class:'text-muted'},data.archive ? data.notice+'，已改用 GitHub 官方 ZIP。选择目录进行安全检查，确认后才写入。' : '选择 SKILL.md 后将下载所在目录进行安全检查，确认后才写入。'),
        data.paths.length>8?filter:null,list,button('重新查找',back));
    });
  }
  function search(){
    const value=query.value.trim();
    if (!value) throw new Error('请填写 GitHub 项目名。');
    return githubStep('查找项目',()=>api('skills/github/projects',{query:value,ref:ref.value.trim()||undefined,confirmed:true}),data=>{
      if (value.includes('/') && data.projects.length===1) return choose(data.projects[0]);
      openDialog('选择公开项目',el('p',{},'请核对作者和项目名。找不到时可以直接输入作者/项目名。'),
        el('div',{class:'stack'},data.projects.map(p=>button(p.repo,()=>choose(p)))),button('重新查找',back));
    });
  }
  query.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();safe(search);}});
  openDialog('从 GitHub 导入 Skill',
    el('label',{},'公开项目',query),
    el('label',{},'分支名（可选，含斜杠的分支请填写完整名称）',ref),
    el('p',{class:'text-muted'},'仅查询 GitHub 公开项目，不上传本地技能。'),
    button('查找项目',search,'primary'));
  query.focus();
}

function readAsBase64(file) {
  return new Promise((resolve,reject)=>{
    const reader = new FileReader();
    reader.onload = ()=>resolve(String(reader.result).split(',',2)[1]);
    reader.onerror = ()=>reject(new Error('无法读取选中的文件。'));
    reader.readAsDataURL(file);
  });
}

async function readSkillFiles(files, id) {
  if (files.length>128 || files.reduce((total,file)=>total+file.size,0)>8*1024*1024) {
    throw new Error('Skill 包最多 128 个文件、8 MB。');
  }
  const rows = await Promise.all(files.map(async file=>({
    path:file.webkitRelativePath || file.name,base64:await readAsBase64(file)
  })));
  return reviewSkill({files:rows,id:id || undefined},Boolean(id));
}

async function updateSkillState(skill, enabled, confirmedRisk = false) {
  await api('skills/enable',{id:skill.id,enabled,confirmed_risk:confirmedRisk});
  await renderSkills();
  queueSkillPreview();
}

function changeSkillState(skill, toggle) {
  const enabled = toggle.checked;
  toggle.checked = skill.enabled;
  if (enabled && skill.safety.risk !== 'low') {
    return openDialog('确认启用此 Skill',skillReport(skill),
      el('p',{},'启用后，匹配的正文和参考节选可能发送给已配置的优化模型。'),
      button('确认启用',async ()=>{
        await updateSkillState(skill,true,true);
        closeDialog();
      },'primary'));
  }
  return safe(()=>updateSkillState(skill,enabled));
}

function chooseSkillFile(selector, id = null) {
  skillUpdate = id;
  $(selector).click();
}

function updateSkill(skill) {
  if (skill.source === 'github') return reviewSkill({id:skill.id,confirmed:true},true);
  openDialog('更新 '+skill.name,
    button('选择新文件',()=>chooseSkillFile('#skill-file',skill.id)),
    button('选择新文件夹',()=>chooseSkillFile('#skill-folder',skill.id)));
}

function deleteSkill(skill) {
  confirmDialog('删除 Skill','确认删除 '+skill.name+'？','确认删除',async ()=>{
    await api('skills/delete',{id:skill.id,confirmed:true});
    await renderSkills();
    queueSkillPreview();
  });
}

async function renderSkills() {
  const version = ++skillRenderVersion;
  const data = await api('skills');
  if (version !== skillRenderVersion) return;
  const rows = data.skills.map(skill=>{
    const toggle = el('input',{type:'checkbox',role:'switch','aria-label':'启用 '+skill.name});
    toggle.checked = skill.enabled;
    toggle.addEventListener('change',()=>changeSkillState(skill,toggle));
    const platform = skill.metadata.platform;
    return el('article',{class:'panel skill-row'},el('div',{class:'section-heading'},
      el('h3',{},skill.name),el('label',{class:'check-row'},toggle,skill.enabled?'已启用':'已停用')),
      el('div',{class:'actions'},el('span',{class:'tag'},skillSources[skill.source] || skill.source),
        el('span',{class:'tag'},!platform || platform==='general'?'通用':platform==='google_flow'?'Google Flow':platform),
        el('span',{class:'tag'},safetyLabels[skill.safety.risk])),
      el('p',{},skill.description),
      el('div',{class:'actions'},button('详情',()=>showSkill(skill.id)),button(skill.source==='github'?'检查更新':'更新',()=>updateSkill(skill)),
        button('删除',()=>deleteSkill(skill),'quiet')));
  });
  $('#skills-list').replaceChildren(...(rows.length ? rows : [empty('暂无 Skills')]));
}

async function showFlowReference() {
  const flow = await api('platform-ref/google_flow');
  const labels = {models:'模型',aspect_ratios:'已核实画幅',outputs:'输出数量',resolutions:'分辨率',thinking:'思考等级'};
  const defaults = {models:'default_model',outputs:'default_outputs',resolutions:'default_resolution',thinking:'default_thinking'};
  const items = Object.entries(labels).filter(([key])=>flow.verified[key]?.length)
    .map(([key,label])=>{
      const selected = flow.verified[defaults[key]];
      return el('p',{},label+' · '+flow.verified[key].join('、')+(selected?'（默认 '+selected+'）':''));
    });
  openDialog('Google Flow 参考知识',
    el('div',{class:'flow-ref-content'},
      flow.verified_source ? el('p',{class:'text-muted'},[flow.verified_at,flow.verified_source].filter(Boolean).join(' · ')) : null,
      ...items,listItems(flow.practices || []),
      listItems((flow.unverified || []).map(value=>value.startsWith('[待核实]')?value:'[待核实] '+value))),
    button('导入更新 JSON',()=>$('#flow-ref-file').click()));
}

function installOptimization(providers) {
  if (!providers.optimization_domains) return;
  const taskDomain = el('select',{id:'task-domain'},
    Object.entries(providers.optimization_domains).map(([value,label])=>el('option',{value},label)));
  const form = $('#compose-form');
  $('.optimize-controls',form).prepend(el('div',{class:'glass-form-field'},
    el('label',{for:'task-domain'},'任务领域'),taskDomain));
  $('#optimize-preferences').after($('.optimize-controls .actions',form));
  $('label[for="tool"]',form).textContent = '目标平台';
  const rawLabel = $('label[for="requirement"]',form);
  rawLabel.classList.remove('sr-only');
  rawLabel.textContent = '原始提示词';
  form.classList.add('xv007');
  $('#optimize-preferences').hidden = false;
  $('#kb-tabs').hidden = false;
  setupTabs($('#intensity-tabs'),'[aria-pressed=true]');
  setupTabs($('#kb-tabs'),'[aria-pressed=true]');
  for (const control of $$('[data-intensity]')) control.addEventListener('click',()=>{
    setPressed($$('[data-intensity]'),control.dataset.intensity,'intensity');
    tabMotion.get($('#intensity-tabs'))?.update();
    queueSkillPreview();
  });
  for (const control of $$('[data-kb-view]')) control.addEventListener('click',()=>safe(()=>setKnowledgeView(control.dataset.kbView)));
  for (const selector of ['#tool','#task-domain',...Object.values(optimizeChecks)]) {
    $(selector).addEventListener('change',queueSkillPreview);
  }

  $('#import-skill-file').addEventListener('click',()=>chooseSkillFile('#skill-file'));
  $('#import-skill-folder').addEventListener('click',()=>chooseSkillFile('#skill-folder'));
  $('#import-skill-github').addEventListener('click',()=>askGithubSkill());
  $('#flow-reference').addEventListener('click',()=>safe(showFlowReference));
  for (const selector of ['#skill-file','#skill-folder']) $(selector).addEventListener('change',event=>{
    const selected = Array.from(event.target.files);
    const id = skillUpdate;
    skillUpdate = null;
    event.target.value = '';
    if (selected.length) safe(()=>readSkillFiles(selected,id));
  });
  $('#flow-ref-file').addEventListener('change',event=>{
    const file = event.target.files[0];
    event.target.value = '';
    if (file) safe(async ()=>{
      if (file.size>48*1024) throw new Error('Flow 参考文件超过 48 KB。');
      let reference;
      try { reference = JSON.parse(await file.text()); }
      catch { throw new Error('Flow 参考文件不是有效的 JSON。'); }
      openDialog('更新 Google Flow 参考知识',
        el('p',{},'载入后会用这份本地文件作为新的参考。'),
        button('确认更新',async ()=>{
          await api('platform-ref/google_flow',{reference,confirmed:true});
          await showFlowReference();
        },'primary'));
    });
  });
  queueSkillPreview();
}


const traceStageLabels = {
  agent:'Agent 优化',semantic_routing:'语义调度',optimization:'专业优化',resource_refinement:'补读后优化'
};
const traceTokenLabels = {
  system:'系统指令',task_input:'任务输入',tool_schema:'工具定义',knowledge:'土豆姐知识库',skill_catalog:'Skill 目录',
  skill_bodies:'Skill 正文',skill_references:'参考文档',platform_reference:'平台参考',history:'续改历史',aesthetic_preferences:'审美偏好'
};
const diagnosisLabels = {missing_info:'缺失信息',logic_conflicts:'逻辑冲突',vague_parts:'模糊表达',failure_risks:'失败风险'};

function dispatchTrace(skills) {
  const list = (items,format,emptyText) => items.length ? listItems(items.map(format)) : el('p',{},emptyText);
  const names = items=>items.length ? items.map(item=>item.name).join('、') : '无';
  const read = file=>{
    const status = {loaded:'完整',limit:'超过容量，未注入',changed:'启停或版本有变，未注入',
      unreadable:'读取失败'}[file.status] || '未注入';
    return file.skill+' / '+file.path+' · '+file.chars.toLocaleString()+' 字符 · '+
      file.estimated_tokens.toLocaleString()+' 估算 Token · '+(file.delivered ? '完整送入上下文' : file.delivered===false ? file.status : status);
  };
  return [
    el('h4',{},'本次采用'),
    el('p',{},skills.declared?.length ? skills.declared.join(' + ') : '未声明采用专业 Skill'),
    el('h4',{},'发现范围'),
    el('p',{},el('strong',{},'已安装 '),
      skills.installed.length ? skills.installed.map(item=>item.name+'（'+
        (item.enabled?'启用':'停用')+'，'+(safetyLabels[item.risk] || item.risk)+'）').join('、') : '无'),
    el('p',{},el('strong',{},'已启用 '),names(skills.enabled)),
    skills.local ? el('p',{},'本地单轮 · '+skills.local.notice+' · 目录估算 '+skills.local.catalog_tokens+' → 0 tokens，实际附带正文约 '+skills.local.body_tokens+' tokens') : null,
    skills.declared ? null : el('p',{},'旧版预选 '+names(skills.preselected)),
    el('p',{},el('strong',{},'模型可发现 '),names(skills.discoverable)),
    el('h4',{},'实际激活与排除'),
    list(skills.activated ?? skills.selected,item=>item.name+' · '+(item.stage==='agent'?'工具调用':item.stage==='optimization_followup'?'优化阶段追加':'语义调度')+
      (item.reason?' · '+item.reason:''),'本次无 Skill 激活。'),
    skills.excluded.length ? el('details',{},el('summary',{},'未选中与排除说明'),
      listItems(skills.excluded.map(item=>item.name+' · '+item.reason))) : null,
    el('h4',{},'实际读取'),
    el('p',{},el('strong',{},'Skill 指令')),
    list(skills.loaded_instructions,read,'本次无指令读取。'),
    el('p',{},el('strong',{},'参考文件')),
    list(skills.loaded_references,read,'本次无参考读取。')
  ];
}

function cacheRate(usage) {
  const {input_tokens:total,cache_hit_tokens:hit,cache_miss_tokens:miss}=usage;
  if (![total,hit,miss].every(Number.isSafeInteger) || total<=0 || hit<0 || miss<0 || hit+miss!==total) return '';
  return ' · 缓存命中率 '+(100*hit/total).toFixed(1)+'%';
}

function optimizationTrace(result) {
  const trace = result.trace;
  const skills = trace.skills_trace;
  const semantic = trace.semantic_intent;
  const tokenValue = value=>Number.isInteger(value) ? value.toLocaleString() : '未返回';
  const facts = Object.entries(diagnosisLabels).flatMap(([key,label])=>{
    const values = semantic.diagnosis?.[key] || [];
    return values.length ? [el('h4',{},label),listItems(values)] : [];
  });
  const reads = skills.loaded_files.map(file=>file.skill+' / '+file.path+' · '+file.chars.toLocaleString()+
    ' 字符 · '+(file.complete?'完整':file.status==='limit'?'超过容量，未注入':'未读取'));
  const costs = Object.entries(traceTokenLabels).map(([key,label])=>label+' '+tokenValue(trace.context_tokens[key] ?? 0));
  return el('div',{class:'optimization-detail'},el('h3',{},'诊断与 Skill 调度'),
    facts.length ? el('div',{class:'optimization-diagnosis'},facts) : el('p',{},'未记录需要补充的诊断项。'),
    trace.semantic_search?.candidates?.length ? el('details',{},
      el('summary',{},'BGE-M3 本地检索 · '+trace.semantic_search.total+' 项中检索 · '+trace.semantic_search.elapsed_ms+' ms'),
      el('p',{},'以下按混合得分排序，余弦相似度不代表采用概率。'),
      listItems(trace.semantic_search.candidates.map(row=>row.name+' · '+row.similarity))) : null,
    ...(Array.isArray(skills.installed) ? dispatchTrace(skills) : [
      el('h4',{},'辅助预选'),skills.preselected.length ? listItems(skills.preselected.map(item=>item.name)) : el('p',{},'无辅助预选。'),
      el('h4',{},'实际激活'),skills.activated.length ? listItems(skills.activated.map(item=>item.name+(item.reason?' · '+item.reason:''))) : el('p',{},'本次无 Skill 激活。'),
      el('h4',{},'实际读取'),reads.length ? listItems(reads) : el('p',{},'本次无 Skill 文件读取。')
    ]),
    trace.knowledge_trace ? el('div',{},el('h4',{},'知识库检索与读取'),
      trace.knowledge_trace.searches.length ? listItems(trace.knowledge_trace.searches.map(e=>
        (e.arguments?.query || '检索')+' · '+(e.matches?.join('、') || e.reason || '无匹配'))) : el('p',{},trace.knowledge_trace.available===false ? '本次未开放工程方法库。' : '本次未检索。'),
      el('p',{},'已送入上下文 '+(trace.knowledge_trace.read.join('、') || '无')),
      el('h4',{},'模型声明采用'),
      trace.contributions.length ? listItems(trace.contributions.map(e=>
        (e.kind==='skill_ids'?'Skill ':'知识卡 ')+e.id+' · '+(e.verified?'成品引文「'+e.quote+'」':'无可核对引文'))) : el('p',{},'未声明采用资料。'),
      trace.rejected.length ? el('div',{},el('h4',{},'未通过校验'),listItems(trace.rejected.map(e=>
        e.kind+' · '+e.id+' · '+e.reason))) : null,
      Object.keys(trace.unused || {}).length ? el('div',{},el('h4',{},'已读未采用'),
        listItems(Object.entries(trace.unused).map(([key,value])=>key+' · '+value))) : null,
      trace.review ? el('p',{},trace.review) : null,
      el('details',{},el('summary',{},'只读工具记录'),listItems(trace.tools.map(e=>
        e.tool+' · '+Object.values(e.arguments || {}).join(' / ')+' · '+(e.delivered?'已送达':e.reason || '未确认')+' · '+e.elapsed_ms+' ms')))) : null,
    !trace.knowledge_trace && skills.applied_guidance.length ? el('div',{},el('h4',{},'实际采纳'),
      listItems(skills.applied_guidance.map(item=>item.id+' · '+item.guidance))) : null,
    el('p',{},(trace.provider==='codex'?'原生会话 ':'模型调用 ')+result.model_calls+' 次'),
    trace.aesthetic_preferences?.items.length ? el('div',{},el('h4',{},'注入的审美偏好'),
      listItems(trace.aesthetic_preferences.items.map(item=>item.title+' · '+item.description))) : null,
    trace.visual_input ? el('p',{},'已选图片 '+trace.visual_input.count+' 张，发送至模型 '+trace.visual_input.sent_count+' 张') : null,
    el('details',{},el('summary',{},'调用链与 Token'),
      trace.text_budget ? el('div',{},
        el('p',{},'应用文本估算 · 首轮 '+tokenValue(trace.text_budget.initial)+' · 含工具资料 '+
          tokenValue(trace.text_budget.used)+' / '+tokenValue(trace.text_budget.limit)+' tokens。未计图片和服务封装，计费请看服务返回用量。'),
        listItems(trace.text_budget.notes)) : null,
      el('p',{},'目录提供 '+skills.available_count+' 项专业 Skill。'),
      listItems(trace.calls.map(call=>(traceStageLabels[call.stage] || call.stage)+' · '+call.elapsed_ms+' ms · 输入 '+
        tokenValue(call.input_tokens)+' · 输出 '+tokenValue(call.output_tokens)+' · 缓存命中 '+tokenValue(call.cache_hit_tokens)+
        ' · 未命中 '+tokenValue(call.cache_miss_tokens)+cacheRate(call)+' · '+(call.estimate ? '估算 '+call.estimate.amount.toFixed(5)+' '+call.estimate.currency : '无费用数据'))),
      el('p',{},'上下文分项估算 Token（按阶段合计）'),listItems(costs)),
    listItems(result.conflict_notes || []));
}

function optimizationDetails(result) {
  if (!('model_calls' in result)) return [];
  const skills = result.matched_skills || [];
  const section = result.trace ? optimizationTrace(result) : el('div',{class:'optimization-detail'},el('h3',{},'Skills 与优化过程'),
    el('p',{},'模型调用 '+result.model_calls+' 次'),
    ...skills.map(skill=>el('div',{class:'method'},el('h3',{},skill.name),
      el('p',{},'元数据 · '+(skill.body_loaded?'已读正文':'仅预选')),
      listItems(skill.references || []))),
    skills.length ? null : el('p',{},'没有选用 Skill。'),
    listItems(result.conflict_notes || []));
  const advisories = result.platform_advisories || [];
  const strategy = Object.entries(result.flow_strategy || {});
  if (!advisories.length && !strategy.length) return [section];
  return [section,el('div',{class:'optimization-detail'},el('h3',{},'Google Flow'),
    ...strategy.map(([key,value])=>el('p',{},el('strong',{},key),' · '+value)),listItems(advisories))];
}

async function copyBridge() {
  const value = await api('bridge', {requirement:requirement(),target:currentTarget(),...optimizationOptions()});
  return copy(value.text);
}

let savedPulseTimer;
function setBusy(active) {
  const generate = $('#generate');
  generate.disabled = active;
  generate.classList.toggle('is-pending', active);
  if (active) {
    clearTimeout(savedPulseTimer);
    generate.classList.remove('is-saved');
  }
  $('#retry-optimize').disabled = active;
  $('#refine-submit').disabled = active;
  $('#cancel-optimize').hidden = !active;
  $('#feedback-cancel').hidden = !active;
  for (const selector of ['#feedback-submit','#pick-reference','#pick-generated']) $(selector).disabled=active;
}

const earlyCancelDelays = [70, 200, 450, 900, 1800, 3600];
const cancelledOperations = new Set();
let cancellationInFlight;

function isCurrentOptimization(run) {
  return state.activeOptimization===run && state.optimizeEpoch===run.epoch &&
    !cancelledOperations.has(run.operation);
}

function sendCancellation(run) {
  clearTimeout(run.cancelTimer);
  cancellationInFlight = api('cancel',{operation:run.operation},AbortSignal.timeout(1500)).catch(()=>{
    // A failed cancellation acknowledgement cannot restore a disconnected stream.
  });
}

function cancelActiveOptimization({fromLearningDetails = false} = {}) {
  const run = state.activeOptimization;
  if (!run || (fromLearningDetails && state.learningDetailsOpen)) return;
  ++state.optimizeEpoch;
  run.pendingCancel = true;
  cancelledOperations.add(run.operation);
  state.activeOptimization = null;
  run.controller.abort();
  if (run.dispatched) {
    sendCancellation(run);
    // The server can acknowledge cancellation before the operation exists. Retry
    // only for this UUID until registration is observed or the retry window ends.
    if (!run.streamStarted) {
      const retry = index=>{
        if (index>=earlyCancelDelays.length || run.streamStarted) return;
        run.cancelTimer = setTimeout(()=>{
          sendCancellation(run);
          retry(index+1);
        },earlyCancelDelays[index]);
      };
      retry(0);
    }
  }
  setBusy(false);
  $('#generation-state').textContent = '已取消当前生成';
  $('#feedback-status').textContent='已取消当前生成';
}

const uploads={reference:[],generated:[]};
const pendingUploads={reference:0,generated:0};
const feedbackCauses={prompt_issue:'提示词问题',missing_reference:'参考图与分工',model_limitation:'模型与平台限制',
  anatomy_structure:'动作与结构',aesthetic_bias:'审美偏差'};

function renderUploads(kind) {
  const list=$('#'+kind+'-list');
  list.hidden=!uploads[kind].length;
  const items=uploads[kind].map((item,index)=>{
    const role=el('input',{type:'text',maxlength:120,value:item.role,placeholder:'可选用途，如构图或光线',
      'aria-label':'参考图 '+(index+1)+' 用途'});
    role.addEventListener('input',()=>{item.role=role.value;});
    return el('div',{class:'visual-row'},
      el('img',{src:'data:'+item.mime+';base64,'+item.data,alt:'图 '+(index+1)}),
      el('label',{},(index+1)+' · '+item.name,kind==='reference'?role:null),
      button('移除',()=>{uploads[kind].splice(index,1);renderUploads(kind);},'quiet'));
  });
  list.dataset.destination=JSON.stringify(destination(state.settings));
  const fallback=el('input',{type:'checkbox',id:kind+'-text-only'});
  fallback.checked=Boolean($('#'+kind+'-text-only')?.checked);
  const notice=state.settings.vision_transport===false ? '当前通道未确认支持看图。' : '';
  const sender=el('small',{class:'text-muted'});
  const describe=()=>{
    sender.textContent=fallback.checked ? '只发送文字与历史上下文，仍在本地校验图片。' :
      '提交时发送至 '+modelName(state.settings)+'，历史仅保存图片信息与摘要。';
  };
  describe();
  fallback.addEventListener('change',describe);
  list.replaceChildren(...items,el('label',{class:'check-row'},fallback,notice+'仅按文字处理（图片不发给模型）'),
    sender);
}

function installUploads(kind,limit) {
  const input=$('#'+kind+'-images');
  $('#pick-'+kind).addEventListener('click',()=>input.click());
  input.addEventListener('change',()=>{
    const files=Array.from(input.files);
    input.value='';
    if (!files.length) return;
    pendingUploads[kind]++;
    safe(async()=>{
      const batch=uploads[kind];
      if (batch.length+files.length>limit) throw Error('最多添加 '+limit+' 张图片。');
      if (files.some(file=>!['image/jpeg','image/png','image/webp'].includes(file.type) || file.size>6*1024*1024)) {
        throw Error('请选择不超过 6 MB 的 PNG、JPEG 或 WebP 图片。');
      }
      const additions=await Promise.all(files.map(async file=>({
        name:file.name,mime:file.type,data:await readAsBase64(file),role:'',size:file.size
      })));
      if (uploads[kind]!==batch || state.activeOptimization) return;
      if (batch.length+additions.length>limit || [...batch,...additions].reduce((sum,file)=>sum+file.size,0)>18*1024*1024) {
        throw Error('图片数量或合计大小超限，单次最多 18 MB。');
      }
      batch.push(...additions);
      renderUploads(kind);
    }).finally(()=>{pendingUploads[kind]--;});
  });
}

function clearUploads(kind) {
  uploads[kind]=[];
  const list=$('#'+kind+'-list');
  list.replaceChildren();
  list.hidden=true;
}

function renderVisualResult(result) {
  const feedback=result.feedback;
  $('#optimizer-result h2').textContent=feedback?'局部修改指令（优先）':'优化后的提示词';
  const panel=$('#feedback-panel');
  panel.hidden=!(result.id && (result.domain==='image' || result.target==='google_flow'));
  if (panel.dataset.revision!==result.id) {
    clearUploads('generated');
    $('#feedback-input').value='';
    $('#feedback-status').textContent='';
    panel.open=false;
    panel.dataset.revision=result.id || '';
  }
  const area=$('#visual-result');
  area.replaceChildren();
  if (result.vision_notice) area.append(el('p',{},result.vision_notice));
  if (result.image_summary?.length) area.append(el('details',{},el('summary',{},'图片识别与分工'),
    listItems(result.image_summary.map((summary,i)=>'图 '+(i+1)+' · '+summary))));
  if (feedback) {
    area.append(el('p',{},el('strong',{},'保留范围　'),feedback.preserve),
      learningCard('反馈诊断',...Object.entries(feedbackCauses).map(([key,label])=>
        el('p',{},el('strong',{},label+'　'),feedback.causes[key]))));
    if (feedback.full_revision) area.append(el('details',{},el('summary',{},'完整修订提示词（备选）'),
      el('pre',{class:'snippet'},feedback.full_revision),button('复制完整修订版',()=>copy(feedback.full_revision))));
    for (const suggestion of feedback.suggestions) {
      const remember=button('确认记住这条偏好',async()=>{
        remember.disabled=true;
        try {
          await changePreference({action:'save',title:suggestion.slice(0,30),description:suggestion,scope:'图像创作'});
          remember.textContent='已记住';
        } catch (error) { remember.disabled=false;throw error; }
      });
      area.append(el('div',{class:'actions'},el('p',{},suggestion),remember));
    }
  }
  area.hidden=!area.childElementCount;
}

async function optimize(refine = false, feedback = false) {
  if (state.activeOptimization) return;
  const previous = state.result;
  const raw = refine ? previous?.requirement : requirement();
  const instruction = refine ? $(feedback?'#feedback-input':'#refine-input').value.trim() : '';
  const kind=feedback?'generated':'reference';
  if (pendingUploads[kind]) throw Error('图片正在读取，请稍后提交。');
  const images=refine && !feedback ? [] : uploads[kind].map(item=>({...item}));
  const textOnly=$('#'+kind+'-text-only')?.checked || false;
  if (feedback && !images.length) throw Error('请先添加生成结果图。');
  const target = currentTarget();
  const options = refine ? {allow_methods:$('#allow-methods').checked,local_first:$('#local-first').checked,auto_match_skills:$('#auto-match-skills').checked} : optimizationOptions();
  if (!raw || (refine && !instruction)) throw new Error('请写下希望继续修改的地方。');
  const run = {operation:crypto.randomUUID(),epoch:++state.optimizeEpoch,controller:new AbortController(),
    dispatched:false,streamStarted:false,pendingCancel:false};
  state.activeOptimization = run;
  setBusy(true);
  $('#generation-state').textContent = '正在读取模型设置…';
  try {
    const config=await api('settings',undefined,run.controller.signal);
    if (cancellationInFlight) await cancellationInFlight;
    if (!isCurrentOptimization(run)) return;
    state.settings=config;
    if (!config.enabled) {
      status(true);
      openDialog('先配置一个模型', el('p', {}, '配置后可从这个输入框直接优化。现在也可以复制元提示词到你已在使用的 AI。'),
        el('div', {class:'actions'}, button('复制元提示词', copyBridge),
          button('打开模型设置', () => {closeDialog();show('settings');},'primary')));
      return;
    }
    if (images.length && !textOnly && $('#'+kind+'-list').dataset.destination!==JSON.stringify(destination(config))) {
      renderUploads(kind);
      throw Error('模型设置已变更，请核对图片接收方后重新提交。');
    }
    if (images.length && !textOnly && !config.vision_transport) {
      throw Error('当前通道未确认支持看图。请切换视觉模型或勾选仅按文字处理后再提交。');
    }
    if (images.length && feedback) $('#feedback-status').textContent='正在诊断生成结果…';
    $('#generation-state').textContent = '正在请 ' + modelName(config) + ' 优化…';
    let received=0;
    run.dispatched = true;
    const result=await compileStream({
      requirement:raw,target,operation:run.operation,confirmed:true,...destination(config),...options,
      tools_disabled:$('#tools-disabled')?.checked || false,
      revision_id:refine ? previous.id : undefined,instruction,images,text_only:textOnly,mode:feedback?'feedback':'compile'
    }, (event)=>{
      if (event.type==='started') {
        run.streamStarted=true;
        if (run.pendingCancel) sendCancellation(run);
      }
      if (!isCurrentOptimization(run)) return;
      if (event.type==='phase') {
        received = 0;
        $('#generation-state').textContent = (traceStageLabels[event.phase] || '优化')+'中…';
      }
      if (event.type==='thinking' && !received) $('#generation-state').textContent='模型正在推理…';
      if (event.type==='delta') {
        received+=event.text.length;
        $('#generation-state').textContent='正在接收模型输出 · '+received+' 字符';
      }
    },run.controller.signal);
    if (!isCurrentOptimization(run)) return;
    state.result=result;
    if (images.length) clearUploads(kind);
    $('#refine-input').value='';
    renderOutput();
    $('#generation-state').textContent='已优化并保存到历史';
    const generate = $('#generate');
    generate.classList.add('is-saved');
    clearTimeout(savedPulseTimer);
    savedPulseTimer = setTimeout(() => generate.classList.remove('is-saved'), 600);
    $('#optimizer-result h2').scrollIntoView({block:'nearest'});
  } catch (error) {
    if (!isCurrentOptimization(run)) return;
    if (feedback) $('#feedback-status').textContent=error.message;
    $('#generation-state').textContent=error.message;
    throw error;
  } finally {
    cancelledOperations.delete(run.operation);
    if (state.activeOptimization===run) {
      state.activeOptimization=null;
      setBusy(false);
    }
  }
}

function learningCard(title, ...content) {
  return el('article',{class:'lesson'}, el('h3',{},title),...content);
}

function listItems(items) {
  return items.length ? el('ul',{},items.map((value)=>el('li',{},value))) : null;
}

function sourceLabel(value) {
  return {primary_pstack:'pstack 原文 · MIT',secondary_interpretation:'网站整理或教学解读',
    imported_unverified:'本地导入 · 尚未核验'}[value] || '来源待确认';
}

function renderOutput() {
  const result=state.result;
  $('#optimizer-result').hidden=!result;
  if (!result) {
    updateLearningDetails();
    return;
  }
  renderVisualResult(result);
  $('#compiled-prompt').textContent=result.compiled_prompt;
  const metrics=result.provider_usage;
  $('#model-usage').hidden=!metrics;
  if (metrics) {
    const fields=[modelName({provider:metrics.provider,model:metrics.model || '型号未知'}),
      {subscription:'订阅额度',api:'API 计费',local:'本机模型'}[metrics.billing]];
    const usage=metrics.usage || {};
    for (const [key,label] of Object.entries({input_tokens:'输入',output_tokens:'输出',thinking_tokens:'推理',
      cache_hit_tokens:'缓存命中',cache_miss_tokens:'缓存未命中'})) {
      if (Number.isInteger(usage[key])) fields.push(label+' '+usage[key].toLocaleString()+' Token');
    }
    if (!Object.keys(usage).length) fields.push('用量未知');
    if (metrics.billing==='api') {
      fields.push(metrics.estimate
        ? new Intl.NumberFormat('zh-CN',{style:'currency',currency:metrics.estimate.currency,maximumFractionDigits:8})
          .format(metrics.estimate.amount)+' 估算（以官网实时计费和时段为准）'
        : '费用未知');
    }
    $('#model-usage').textContent=fields.filter(Boolean).join(' · ')+cacheRate(usage);
  }
  $('#resource-summary')?.remove();
  if (result.trace?.skills_trace) {
    const adopted = result.trace.skills_trace.declared || [];
    const rounds = result.model_calls ? ' · 模型调用 '+result.model_calls+' 次' : '';
    const summary = adopted.length ? '模型声明采用 '+adopted.join(' + ') : '未声明采用 Skill';
    $('#compiled-prompt').after(el('p',{id:'resource-summary',class:'text-muted'},summary+rounds));
  }
  $('#intent-warning')?.remove();
  if (result.intent_review?.length) {
    $('#refine-form').before(el('p',{id:'intent-warning',role:'status'},'复制前请核对，以下要求未逐字出现（可能已改写）　'+result.intent_review.join(' · ')));
  }
  $('#refine-form').hidden=!result.id;
  const details=$('#learning-content');
  cancelBatch(details);
  details.replaceChildren(
    learningCard('AI 对需求的理解',el('small',{class:'tag'},'AI 建议'),
      el('p',{},result.intent_summary || result.requirement),
      listItems(result.assumptions || []),
      (result.clarifying_questions || []).length ? el('h3',{},'仍可确认') : null,
      listItems(result.clarifying_questions || [])),
    learningCard(result.trace && result.domain!=='coding'
                       ? '选用的方法与来源' : '选用的工程方法与来源', ...(result.sources || []).map((source)=>
      el('div',{class:'method'},el('span',{class:'tag'},sourceLabel(source.source_type)),
        el('h3',{},source.title),
        source.reason && !result.trace?.knowledge_trace ? el('p',{},'AI 选用理由　'+source.reason) : null,
        source.verbatim_en ? el('blockquote',{},source.verbatim_en) : el('p',{},'可查看原始资料索引。'),
        sourceLink(source.source_url,'打开来源'))),
      !(result.sources || []).length ? el('p',{},'这一版没有引用知识卡。') : null),
    learningCard('这次主要改了什么',
      ...optimizationDetails(result),
      el('details',{},el('summary',{},'我的原话'),el('pre',{class:'snippet'},result.requirement)),
      listItems(result.key_differences || [])),
    learningCard('可以学到什么',
      ...(result.learned_terms || []).map((item)=>el('p',{},el('strong',{},item.term),'　'+item.explanation)),
      !(result.learned_terms || []).length ? el('p',{},'这次没有必要引入新术语。') : null)
  );
  updateLearningDetails();
  if (state.learningDetailsOpen) stagger(details,$$('.lesson',details));
}

function sourceLink(url, label) {
  const parsed = new URL(url);
  if (parsed.protocol !== 'https:') return el('span', {}, label);
  return el('a', {href: parsed.href, target: '_blank', rel: 'noopener noreferrer'}, label);
}

function kbDetail(entry, personal, catalogs, license) {
  const note = el('textarea', {id: 'kb-note', rows: '3', maxlength: '8000', placeholder: '记下你自己的理解或操作经验。'});
  note.value = personal.note || '';
  const details = el('section', {class: 'panel knowledge-detail'}, el('span', {class: 'tag'}, entry.category),
    el('h2', {}, entry.title_zh), el('p', {}, entry.zh_summary));
  const learning = [
    ['为什么有效', entry.why_it_works], ['什么时候用', entry.when_to_use],
    ['实用案例 · 教学示例', entry.example_text], ['容易踩的坑', entry.anti_pattern]
  ];
  details.append(el('div', {class: 'lesson-list'}, learning.map(([title, content]) =>
    el('article', {class: 'lesson'}, el('h3', {}, title), el('p', {}, content)))));
  if (entry.verbatim_en) details.append(el('details', {}, el('summary', {}, 'Lauren Tan 的英文原文 · pstack'),
    el('pre', {class: 'snippet', tabindex: '0'}, entry.verbatim_en)));
  details.append(el('div', {class: 'stack'},
    sourceLink(entry.source_url, '查看来源 · ' + sourceLabel(entry.source_type)),
    el('small', {class: 'text-muted'}, '记录时间 ' + entry.verified_at.slice(0, 10) +
      (entry.revision ? ' · ' + entry.revision.slice(0, 9) : '')),
    ...(entry.primary_links || []).slice(0,6).map((link)=>sourceLink(link,'索引引用 · '+new URL(link).hostname)),
    el('details', {}, el('summary', {}, '许可证与参考索引'),
      el('pre', {class: 'snippet'}, license),
      ...catalogs.map((catalog) => el('p', {}, sourceLink(catalog.url, '参考索引 · ' + catalog.url))))));
  const marked = el('input', {type: 'checkbox', id: 'kb-bookmark'});
  marked.checked = Boolean(personal.bookmarked);
  async function saveNote() {
    await api('note', {source_id: entry.id, note: note.value, bookmarked: marked.checked});
    personal.note = note.value;
    personal.bookmarked = marked.checked;
    toast(marked.checked ? '知识条目已收藏，笔记已保存' : '已保存在我的知识笔记');
  }
  details.append(el('label', {for: 'kb-note'}, '我的笔记', note),
    el('label', {class: 'check-row', for: marked.id}, marked, '收藏这条知识'),
    el('div', {class: 'actions'}, button('保存笔记和收藏', saveNote),
      entry.example_text ? button('将案例带入优化器', () => {
        $('#requirement').value=entry.example_text;
        state.result=null;
        show('generator');
        queueSkillPreview();
      }, 'primary') : null));
  return details;
}

async function renderKb() {
  const version=++state.kbRequest;
  const target=$('#kb-content');
  cancelBatch(target);
  const previousDetail = $('.knowledge-detail',target);
  cancelBatch(previousDetail?.parentElement);
  cancelBatch(previousDetail);
  const query=new URLSearchParams({q:$('#kb-query').value,category:$('#kb-category').value,offset:state.kbOffset});
  const page=await api('kb?'+query);
  if (version!==state.kbRequest || state.view!=='kb') return;
  if (!page.entries.length && !state.selectedKb) {
    target.replaceChildren(empty('没有匹配的条目','试试「重构」「验收」或英文提示词。'));
    return;
  }
  const sidebar=el('div',{class:'stack'});
  const detail=el('div');
  const select=(item,note,catalogs=page.catalogs,license=page.license)=>{
    state.selectedKb=item.id;
    for (const card of sidebar.querySelectorAll('.kb-card')) {
      const active=card.dataset.id===item.id;
      card.setAttribute('aria-pressed',String(active));
      card.classList.toggle('current',active);
    }
    cancelBatch(detail);
    cancelBatch(detail.firstElementChild);
    detail.replaceChildren(kbDetail(item,note,catalogs,license));
    stagger(detail, [detail.firstElementChild]);
    stagger(detail.firstElementChild, $$('.lesson',detail));
  };
  for (const row of page.entries) {
    const note=page.notes[row.id] || (page.notes[row.id]={});
    const card=el('button',{class:'entry kb-card',type:'button','data-id':row.id},
      el('span',{class:'tag'},row.category),el('h3',{},row.title_zh));
    card.addEventListener('click',()=>select(row,note));
    sidebar.append(card);
  }
  sidebar.append(el('div',{class:'actions'},
    state.kbOffset ? button('上一页',()=>{state.kbOffset-=30;state.selectedKb=null;return renderKb();}) : null,
    page.more ? button('下一页',()=>{state.kbOffset+=30;state.selectedKb=null;return renderKb();}) : null,
    el('small',{class:'text-muted'},page.total+' 条')));
  target.replaceChildren(sidebar,detail);
  stagger(target, $$('.kb-card',sidebar));
  const active=page.entries.find((item)=>item.id===state.selectedKb);
  if (!active && state.selectedKb) {
    const requested=state.selectedKb;
    const response=await api('kb/item?'+new URLSearchParams({id:state.selectedKb}));
    if (version===state.kbRequest && state.view==='kb' && state.selectedKb===requested) select(response.item,response.note,response.catalogs,response.license);
  } else {
    const row=active || page.entries[0];
    select(row,page.notes[row.id] || {});
  }
}

function confirmDialog(title, message, label, onConfirm, style = 'destructive') {
  openDialog(title, el('p', {}, message), button(label, async () => {
    const after = await onConfirm();
    closeDialog();
    if (typeof after === 'function') await after();
  }, style));
}

function openDialog(title, ...content) {
  activeDropdown?.close(true);
  closingDropdown?.close(true);
  $('#dialog-content').replaceChildren(el('div', {class: 'section-heading'}, el('h2', {id: 'dialog-title'}, title),
    button('关闭', () => closeDialog(), 'quiet')), ...content.filter(node=>node!=null));
  if (dialog.classList.contains('is-leaving')) {
    const visual = getComputedStyle(dialog);
    const start = {transform: visual.transform, opacity: visual.opacity};
    clearTimeout(dialogCloseTimer);
    dialog.classList.replace('is-leaving', 'is-reopening');
    dialogResume?.cancel();
    dialogResume = dialog.animate(reducedMotion.matches ? [{opacity:start.opacity},{opacity:1}] :
      [start, {transform:'none',opacity:1}], {duration:150,easing:'ease-out'});
    dialog.querySelector('button')?.focus();
  } else if (!dialog.open) {
    dialog.showModal();
  }
}

function editEntry(kind, item = {}) {
  const title = el('input', {id: 'entry-title', maxlength: '150', type: 'text', value: item.title || ''});
  const body = el('textarea', {id: 'entry-body', maxlength: '32000', rows: '9'});
  body.value = item.body || '';
  openDialog(item.id ? '编辑' + typeLabels[kind] : '保存' + typeLabels[kind],
    el('label', {for: title.id}, '标题', title), el('label', {for: body.id}, '提示词', body),
    el('div', {class: 'actions'}, button('保存', async () => {
      await api('save', {kind, id: item.id, title: title.value, body: body.value, draft: item.draft || {}});
      closeDialog();
      toast('已保存' + typeLabels[kind]);
      if (state.view === 'library') await renderLibrary();
    }, 'primary')));
  title.focus();
}

async function useEntry(item) {
  clearUploads('reference');
  clearUploads('generated');
  const original=(item.draft?.requirement || item.body).slice(0,6500);
  const target=normalizeTarget(item.draft?.target);
  $('#requirement').value=original;
  $('#tool').value=target;
  setOptimizationOptions(item.draft?.optimization);
  const runId=item.draft?.revision_id;
  const preview=item.kind==='history' ? {
    id:runId,compiled_prompt:item.body,requirement:original,target
  } : null;
  state.result=preview;
  show('generator');
  if (!runId) return;
  try {
    const saved=await api('revision?'+new URLSearchParams({id:runId}));
    if (state.result!==preview) return;
    const resolvedTarget=normalizeTarget(saved.target);
    $('#tool').value=resolvedTarget;
    state.result={...saved.result,id:saved.id,requirement:saved.requirement,target:resolvedTarget};
    setOptimizationOptions(saved.result.optimization);
    renderOutput();
  } catch (error) {
    if (state.result===preview) {
      delete preview.id;
      renderOutput();
      toast(error.message);
    }
  }
}

function entryCard(item) {
  const preview = item.body.length > 155 ? item.body.slice(0, 155) + '…' : item.body;
  const card = el('article', {class: 'entry', 'data-entry': item.id}, el('small', {class: 'tag'}, typeLabels[item.kind]),
    el('h3', {}, item.title), el('p', {}, preview));
  const actions = el('div', {class: 'actions'});
  actions.append(button('查看', () => openDialog(item.title, el('pre', {class: 'snippet'}, item.body),
    button('复制', () => copy(item.body), 'primary')), 'quiet'));
  actions.append(button('复制', () => copy(item.body), 'quiet'), button('复用', () => useEntry(item)));
  if (item.kind !== 'history') actions.append(button('编辑', () => editEntry(item.kind, item), 'quiet'));
  actions.append(button('删除', () => confirmDialog('删除' + typeLabels[item.kind],
    '将从本机移除「' + item.title + '」。', '确认删除', async () => {
      await api('delete', {id: item.id});
      return async () => {
        const version = state.libraryRequest;
        const positions = await dismissEntry(card);
        if (state.view === 'library' && version === state.libraryRequest) await renderLibrary(positions);
        toast('已删除');
      };
    }), 'quiet'));
  card.append(actions);
  return card;
}

async function renderLibrary(positions) {
  const version = ++state.libraryRequest;
  const kind = state.libraryKind;
  setPressed($$('[data-kind]'), kind, 'kind');
  tabMotion.get($('#library-tabs'))?.update();
  const target = $('#library-content');
  cancelBatch(target);
  if (!target.children.length) target.replaceChildren(el('p', {class:'text-muted', role:'status'}, '正在读取当前分类…'));
  const query = $('#library-query').value;
  if (kind === 'bookmarks') {
    const {entries, notes} = await api('kb/bookmarks?' + new URLSearchParams({q: query}));
    if (version !== state.libraryRequest || state.view !== 'library') return;
    const marked = entries.filter(({id}) => notes[id]?.bookmarked || notes[id]?.note);
    const cards = marked.map((entry) => el('article', {class: 'entry'}, el('h3', {}, entry.title_zh),
      el('p', {}, notes[entry.id]?.note || entry.zh_summary),
      button('打开知识', () => { state.selectedKb = entry.id; $('#kb-query').value = ''; $('#kb-category').value = ''; show('kb'); }, 'quiet')));
    target.replaceChildren(cards.length ? el('div', {class: 'collection'}, cards) : empty('暂无匹配的知识收藏与笔记'));
    stagger(target, cards);
    return;
  }
  const options = new URLSearchParams({kind, q: query, offset: state.offset});
  const {items, more} = await api('library?' + options);
  if (version !== state.libraryRequest || state.view !== 'library') return;
  target.replaceChildren(items.length ? el('div', {class: 'collection'}, items.map(entryCard)) :
    empty('这里还没有匹配记录', kind === 'history' ? '在生成器创建的提示词会记到历史。' : '你可以在生成结果里收藏或保存模板。'));
  stagger(target, $$('.entry',target), positions);
  if (state.offset || more) {
    const navigation = el('div', {class: 'actions'});
    if (state.offset) navigation.append(button('上一页', () => { state.offset -= 100; return renderLibrary(); }));
    if (more) navigation.append(button('下一页', () => { state.offset += 100; return renderLibrary(); }));
    target.append(navigation);
  }
}

const cliProviders=['codex','antigravity'];
const keyProviders=['deepseek','openai','gemini','claude'];
const modelEfforts={codex:['minimal','low','medium','high','xhigh'],antigravity:['none','low','medium','high','xhigh','max'],
  deepseek:['low','high','max']};
const effortsZh={minimal:'极低',none:'关闭',low:'低',medium:'中',high:'高',xhigh:'很高',max:'最高'};
let modelChoices=[];
let formProvider='';
let settingsEdits=0, settingsLoad=0;
const profileInputs={endpoint:'#ai-endpoint',model:'#ai-model',cli_path:'#ai-cli-path',effort:'#ai-effort',codex_network:'#codex-network',
  thinking:'#ai-thinking',currency:'#ai-currency',input_price:'#ai-input-price',cache_price:'#ai-cache-price',output_price:'#ai-output-price'};
const drafts={};

function configureEffort(provider, selection='') {
  const supported=modelChoices.find((model)=>model.id===$('#ai-model').value)?.efforts;
  const values=supported?.length ? supported : modelEfforts[provider] || [];
  $('#ai-effort').replaceChildren(el('option',{value:''},'服务默认'),
    ...values.map((value)=>el('option',{value},effortsZh[value] || value)));
  $('#ai-effort').value=values.includes(selection)?selection:'';
  $('#ai-effort').disabled=provider==='deepseek' && $('#ai-thinking').value==='disabled';
}

function providerFields(config) {
  const provider=$('#ai-provider').value;
  const cli=cliProviders.includes(provider);
  $('#cli-field').hidden=!cli;
  $('#codex-network-field').hidden=provider!=='codex';
  $('#detect-cli').hidden=!cli;
  $('#antigravity-login').hidden=provider!=='antigravity';
  $('#endpoint-field').hidden=!['openai','ollama'].includes(provider);
  $('#key-field').hidden=!keyProviders.includes(provider);
  $('#thinking-field').hidden=provider!=='deepseek';
  $('#price-field').hidden=provider!=='deepseek';
  $('#effort-field').hidden=!modelEfforts[provider];
  $('#ai-endpoint').placeholder=provider==='ollama'?'http://127.0.0.1:11434':'https://api.openai.com/v1';
  $('#provider-help').textContent={
    codex:'使用官方 Codex CLI 登录 ChatGPT。在模型栏留空可使用 CLI 默认模型。',
    antigravity:'Xv 使用独立的 Antigravity 配置。首次使用时，保存设置，点「登录 Google」，再更新模型列表。',
    deepseek:'直接连接 api.deepseek.com。先保存密钥，再更新模型列表并选定模型。',
    openai:'填写你信任的服务及其模型名称。密钥仅用于对应的接收地址。',
    gemini:'使用 Google AI Studio 签发的 API Key。',
    claude:'使用 Anthropic Console 签发的 API Key。',
    ollama:'仅连接本机回环地址。请先安装模型。'
  }[provider];
  $('#key-state').textContent=config.key_status?.[provider]?'这项服务有已保存的加密密钥':'此服务未保存密钥';
}

function profileDraft() {
  return Object.fromEntries(Object.entries(profileInputs).map(([key,id])=>[key,$(id).value]));
}

function showProfile(config, provider) {
  modelChoices=[];
  $('#ai-models').replaceChildren();
  const profile=drafts[provider] || config.profiles?.[provider] || {};
  for (const [key,id] of Object.entries(profileInputs)) {
    if (key!=='effort') $(id).value=profile[key] ?? ({thinking:'default',currency:'CNY',codex_network:'auto'}[key] || '');
  }
  configureEffort(provider,profile.effort);
  $('#ai-key').value='';
  formProvider=provider;
  providerFields(config);
}

function applySettings(config) {
  $('#ai-enabled').checked=config.enabled;
  $('#ai-provider').value=config.provider;
  showProfile(config,config.provider);
  status();
}

async function loadSettings() {
  const version = ++settingsLoad;
  const edits = settingsEdits;
  const config = await api('settings');
  if (version!==settingsLoad) return;
  state.settings = config;
  queueSkillPreview();
  if (edits===settingsEdits) applySettings(config);
}

async function savedSelection() {
  const config=await api('settings');
  if ($('#ai-provider').value!==config.provider) throw new Error('请先保存这项服务的配置。');
  return config;
}

async function testModel() {
  const config=await savedSelection();
  openDialog('测试已保存的模型接入',el('p',{},modelName(config)),
    el('p',{},'仅检查登录或模型列表。'),
    button('确认测试',async ()=>{
      const value=await api('model/test',{...destination(config),confirmed:true});
      closeDialog();
      toast(value.status);
    },'primary'));
}

async function refreshModels() {
  const config=await savedSelection();
  const response=await api('model/list',{...destination(config),confirmed:true});
  if ($('#ai-provider').value!==config.provider) return;
  modelChoices=response.models;
  $('#ai-models').replaceChildren(...modelChoices.map((item)=>el('option',{value:item.id},item.label)));
  configureEffort(config.provider,$('#ai-effort').value);
  $('#ai-model').focus();
  toast('已读取 '+modelChoices.length+' 个模型，可以在模型栏选择');
}

async function openSearch() {
  const search = el('input', {id: 'global-query', type: 'search', placeholder: '搜索知识、收藏、模板和历史'});
  const results = el('div', {class: 'stack'});
  let level = 0;
  openDialog('全局搜索', el('label', {class: 'sr-only', for: search.id}, '输入关键词'), search, results);
  search.addEventListener('input', () => safe(async () => {
    const current = ++level;
    cancelBatch(results);
    const q = search.value.trim();
    if (!q) { results.replaceChildren(); return; }
    const params = new URLSearchParams({q});
    const [knowledge, library] = await Promise.all([api('kb?' + params), api('library?' + params)]);
    if (current !== level || !dialog.open || !results.isConnected || dialog.classList.contains('is-leaving')) return;
    const matches = [
      ...knowledge.entries.slice(0, 7).map((item) => button('知识 · ' + item.title_zh, () => {
        closeDialog(); state.selectedKb = item.id; $('#kb-query').value = ''; $('#kb-category').value = ''; show('kb');
      })),
      ...library.items.slice(0, 7).map((item) => button(typeLabels[item.kind] + ' · ' + item.title, () =>
        openDialog(item.title, el('pre', {class: 'snippet'}, item.body), button('复制', () => copy(item.body), 'primary'))))
    ];
    results.replaceChildren(...(matches.length ? matches : [empty('没有匹配结果')]));
    stagger(results, matches);
  }));
  search.focus();
}

function backupDownload(value) {
  const blob = new Blob([JSON.stringify(value, null, 2)], {type: 'application/json'});
  const url = URL.createObjectURL(blob);
  const link = el('a', {href: url, download: 'Xv-备份-' + new Date().toISOString().slice(0, 10) + '.json'});
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  toast('已请求保存 JSON 备份');
}

async function importFile(file) {
  if (file.size > 32 * 1024 * 1024) throw new Error('备份文件过大，无法读入。');
  let value;
  try {
    value = JSON.parse((await file.text()).replace(/^\ufeff/, ''));
  } catch {
    throw new Error('JSON 已损坏，请重新选择 Xv 导出的备份文件。');
  }
  openDialog('合并备份', el('p', {}, '文件　' + file.name + '。相同编号的现有记录会保留。'),
    button('确认导入', async () => {
      const result = await api('import', value);
      closeDialog();
      toast('导入完成，新增 ' + result.added + ' 条记录或笔记');
      if (state.view === 'library') await renderLibrary();
    }, 'primary'));
}

let activeDropdown, closingDropdown;

function glassIcon(path) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const stroke = document.createElementNS(svg.namespaceURI,'path');
  svg.setAttribute('viewBox','0 0 20 20');
  svg.setAttribute('aria-hidden','true');
  stroke.setAttribute('d',path);
  svg.append(stroke);
  return svg;
}

function installDropdown(source, suggestions) {
  const editable = Boolean(suggestions);
  const host = el('div',{class:editable ? 'glass-field glass-field-editable' : 'glass-field'});
  const label = source.labels[0];
  const caption = el('span',{class:'glass-field-caption',id:source.id+'-glass-value'});
  const arrow = el('span',{class:'glass-field-arrow'},glassIcon('m5 8 5 5 5-5'));
  const trigger = editable ? source : el('button',{type:'button',class:'glass-field-button'},caption,arrow);
  const opener = editable ? el('button',{type:'button',class:'glass-model-arrow',tabindex:'-1',
    'aria-label':'展开模型列表'},arrow) : trigger;
  const list = el('div',{id:source.id+'-glass-list',class:'glass-list',role:'listbox'});
  const panel = el('div',{class:'glass-picker',hidden:''},list);
  let options = [], rows = [], active = -1, filter = '', prefix = '', prefixAt = 0, motion;
  let choosingOption = false;
  const picker = {host,panel,trigger,close,position,refreshMotion};
  if (label) {
    label.id ||= source.id+'-glass-label';
    trigger.setAttribute('aria-labelledby',editable ? label.id : label.id+' '+caption.id);
    list.setAttribute('aria-labelledby',label.id);
  }
  trigger.setAttribute('role','combobox');
  trigger.setAttribute('aria-expanded','false');
  trigger.setAttribute('aria-controls',list.id);
  if (editable) {
    trigger.setAttribute('aria-autocomplete','list');
    opener.setAttribute('aria-controls',list.id);
  } else {
    source.classList.add('glass-native-select');
    source.tabIndex = -1;
    source.setAttribute('aria-hidden','true');
    label?.addEventListener('click',event=>{
      event.preventDefault();
      trigger.focus();
    });
  }
  // Keep programmatic selection compatible with the form and existing consumers.
  for (const key of editable ? ['value'] : ['value','selectedIndex']) {
    const prototype = editable ? HTMLInputElement.prototype : HTMLSelectElement.prototype;
    const native = Object.getOwnPropertyDescriptor(prototype,key);
    Object.defineProperty(source,key,{
      configurable:true,
      get() { return native.get.call(this); },
      set(value) { native.set.call(this,value); sync(); }
    });
  }
  source.before(host);
  host.append(source,opener);
  document.body.append(panel);

  function setExpanded(open) {
    trigger.setAttribute('aria-expanded',String(open));
    if (editable) opener.setAttribute('aria-expanded',String(open));
    host.classList.toggle('is-expanded',open);
    panel.inert = !open;
  }

  function sync() {
    if (editable) {
      opener.disabled = source.disabled;
    } else {
      const option = source.selectedOptions[0];
      caption.textContent = option?.label || '';
      trigger.disabled = source.disabled;
    }
    if (activeDropdown === picker) {
      if (source.disabled) close(true);
      else rebuild();
    }
  }

  function highlight(index, scroll = false) {
    active = index;
    rows.forEach((row,i)=>row.classList.toggle('is-highlighted',i===active));
    if (index<0) trigger.removeAttribute('aria-activedescendant');
    else {
      trigger.setAttribute('aria-activedescendant',rows[index].id);
      if (scroll) rows[index].scrollIntoView({block:'nearest'});
    }
  }

  function rebuild() {
    const prior = options[active]?.value;
    const query = filter.trim().toLocaleLowerCase();
    options = [...(suggestions || source).options]
      .filter(option=>!option.hidden && (!editable || !query ||
        [option.value,option.label].some(text=>text.toLocaleLowerCase().includes(query))));
    if (!options.length) {
      close(true);
      return false;
    }
    rows = options.map((option,index)=>{
      const selected = editable ? source.value===option.value : option.selected;
      const main = editable ? option.value : option.label;
      const note = editable && option.label!==main ? option.label : '';
      return el('div',{role:'option',id:list.id+'-'+index,class:'glass-option',
        'aria-selected':String(selected),'aria-disabled':String(option.disabled)},
        el('span',{class:'glass-option-copy'},el('span',{},main),note && el('small',{},note)),
        selected && el('span',{class:'glass-option-check'},glassIcon('m4 10 4 4 8-8')) || null);
    });
    cancelBatch(list);
    list.replaceChildren(...rows);
    const keep = options.findIndex(option=>option.value===prior && !option.disabled);
    const selected = options.findIndex(option=>!option.disabled &&
      (editable ? source.value===option.value : option.selected));
    highlight(keep>=0 ? keep : selected);
    position();
    if (!panel.hidden) stagger(list,rows);
    return true;
  }

  function position() {
    if (activeDropdown!==picker || panel.hidden) return;
    const rect = host.getBoundingClientRect();
    const viewport = document.documentElement;
    const topEdge = 16, gutter = 16, gap = 12;
    if (!rect.width || rect.bottom<=topEdge || rect.top>=viewport.clientHeight-topEdge) {
      close(true);
      return;
    }
    const width = Math.min(rect.width,viewport.clientWidth-gutter*2);
    panel.style.width = width+'px';
    const below = viewport.clientHeight-rect.bottom-gap-topEdge;
    const above = rect.top-gap-topEdge;
    const flip = below<Math.min(list.scrollHeight+2,288) && above>below;
    const room = flip ? above : below;
    if (room<44) {
      close(true);
      return;
    }
    panel.style.left = Math.max(gutter,Math.min(rect.left,viewport.clientWidth-gutter-width))+'px';
    panel.style.top = flip ? 'auto' : rect.bottom+gap+'px';
    panel.style.bottom = flip ? viewport.clientHeight-rect.top+gap+'px' : 'auto';
    panel.style.setProperty('--glass-list-room',Math.max(0,room-2)+'px');
    panel.classList.toggle('opens-up',flip);
  }

  function currentFrame() {
    if (panel.hidden) return null;
    const {opacity,transform}=getComputedStyle(panel);
    return {opacity,...(reducedMotion.matches ? {} : {transform})};
  }

  function animatePanel(open, from) {
    motion?.cancel();
    const rest = reducedMotion.matches ? {opacity:1} : {opacity:1,transform:'none'};
    const shift = panel.classList.contains('opens-up') ? 6 : -6;
    const away = reducedMotion.matches ? {opacity:0} : {opacity:0,transform:'translateY('+shift+'px) scale(.965,.86)'};
    motion = panel.animate([from || (open ? away : rest),open ? rest : away],{
      duration:reducedMotion.matches ? 150 : open ? 290 : 180,
      easing:reducedMotion.matches ? 'ease-out' : open
        ? 'linear(0,.18,.48,.76,.94,1.018,1.03,1.014,1)' : 'cubic-bezier(.32,0,.67,0)',
      fill:'forwards'
    });
    const animation = motion;
    animation.finished.then(()=>{
      if (motion!==animation) return;
      if (!open) {
        panel.hidden = true;
        if (closingDropdown===picker) closingDropdown = null;
      }
      motion = null;
      animation.cancel();
    }).catch(()=>{});
  }

  function open(query = '') {
    if (source.disabled) return false;
    filter = query;
    if (activeDropdown===picker) return rebuild();
    const from = currentFrame();
    activeDropdown?.close(true);
    if (closingDropdown && closingDropdown!==picker) closingDropdown.close(true);
    closingDropdown = null;
    activeDropdown = picker;
    active = -1;
    panel.hidden = false;
    setExpanded(true);
    if (!rebuild() || activeDropdown!==picker) return false;
    list.scrollTop = 0;
    if (active>=0) highlight(active,true);
    animatePanel(true,from);
    return true;
  }

  function close(immediate = false) {
    if (activeDropdown===picker) activeDropdown = null;
    const from = currentFrame();
    trigger.removeAttribute('aria-activedescendant');
    setExpanded(false);
    cancelBatch(list);
    if (immediate || panel.hidden) {
      motion?.cancel();
      motion = null;
      panel.hidden = true;
      if (closingDropdown===picker) closingDropdown = null;
    } else {
      closingDropdown = picker;
      animatePanel(false,from);
    }
  }

  function refreshMotion() {
    if (activeDropdown===picker) {
      motion?.cancel();
      motion = null;
      cancelBatch(list);
    } else close(true);
  }

  function select(index) {
    const option = options[index];
    if (!option || option.disabled) return;
    const previous = source.value;
    close();
    source.value = option.value;
    if (previous!==source.value) {
      choosingOption = true;
      try {
        source.dispatchEvent(new Event('input',{bubbles:true}));
        source.dispatchEvent(new Event('change',{bubbles:true}));
      } finally { choosingOption = false; }
    }
  }

  function move(key) {
    const enabled = options.flatMap((option,i)=>option.disabled ? [] : [i]);
    if (!enabled.length) return;
    const step = key==='ArrowUp' ? -1 : 1;
    const pointer = enabled.indexOf(active);
    const direct = key==='Home' ? 0 : key==='End' ? enabled.length-1 : null;
    const index = direct ?? (pointer<0 ? (step<0 ? enabled.length-1 : 0) :
      Math.min(enabled.length-1,Math.max(0,pointer+step)));
    highlight(enabled[index],true);
  }

  opener.addEventListener('click',()=>{
    const alreadyOpen = activeDropdown===picker;
    if (editable) source.focus({preventScroll:true});
    if (alreadyOpen) close();
    else if (activeDropdown!==picker) open();
  });
  trigger.addEventListener('keydown',event=>{
    if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
    const key = event.key;
    const opened = activeDropdown===picker;
    if (key==='Escape' && opened) {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (key==='Tab' && opened) {
      close();
    } else if (['ArrowDown','ArrowUp','Home','End'].includes(key) && (!editable || opened || key.startsWith('Arrow'))) {
      if (!opened && !open()) return;
      event.preventDefault();
      if (opened || active<0 || key==='Home' || key==='End') move(key);
    } else if (key==='Enter' || (key===' ' && !editable)) {
      if (!opened && editable) return;
      event.preventDefault();
      if (event.repeat) return;
      if (opened) select(active);
      else open();
    } else if (!editable && key.length===1) {
      if (!opened && !open()) return;
      event.preventDefault();
      if (performance.now()-prefixAt>700) prefix = '';
      prefixAt = performance.now();
      prefix += key.toLocaleLowerCase();
      const match = options.findIndex(option=>!option.disabled && option.label.toLocaleLowerCase().startsWith(prefix));
      if (match>=0) highlight(match,true);
    }
  });
  if (editable) {
    source.addEventListener('focus',()=>open());
    source.addEventListener('click',()=>{if (activeDropdown!==picker) open();});
    source.addEventListener('input',()=>{if (!choosingOption) open(source.value);});
  }
  list.addEventListener('pointerdown',event=>{if (event.target.closest('.glass-option')) event.preventDefault();});
  list.addEventListener('pointermove',event=>{
    const index = rows.indexOf(event.target.closest('.glass-option'));
    if (index>=0 && !options[index].disabled && active!==index) highlight(index);
  });
  list.addEventListener('click',event=>{
    if (activeDropdown===picker) select(rows.indexOf(event.target.closest('.glass-option')));
  });
  source.addEventListener('change',sync);
  source.form?.addEventListener('reset',()=>queueMicrotask(sync));
  new MutationObserver(sync).observe(suggestions || source,{
    childList:true,subtree:true,characterData:true,attributes:true
  });
  if (editable) new MutationObserver(sync).observe(source,{attributes:true,attributeFilter:['disabled']});
  sync();
  return picker;
}

function installDropdowns() {
  const pickers = $$('select').map(source=>installDropdown(source));
  pickers.push(installDropdown($('#ai-model'),$('#ai-models')));
  document.addEventListener('pointerdown',event=>{
    const picker = activeDropdown;
    if (picker && !picker.host.contains(event.target) && !picker.panel.contains(event.target)) picker.close();
  });
  document.addEventListener('focusin',event=>{
    const picker = activeDropdown;
    if (picker && !picker.host.contains(event.target)) picker.close();
  });
  const reposition = event=>{
    const picker = activeDropdown;
    if (picker && !picker.panel.contains(event.target instanceof Node ? event.target : null)) picker.position();
  };
  window.addEventListener('scroll',reposition,{capture:true,passive:true});
  window.addEventListener('resize',reposition);
  const resize = new ResizeObserver(()=>activeDropdown?.position());
  for (const picker of pickers) resize.observe(picker.host);
  reducedMotion.addEventListener('change',()=>pickers.forEach(picker=>picker.refreshMotion()));
}

function events() {
  installUploads('reference',4);
  installUploads('generated',2);
  $('#feedback-form').addEventListener('submit',event=>{event.preventDefault();safe(()=>optimize(true,true));});
  $('#feedback-cancel').addEventListener('click',()=>cancelActiveOptimization());
  $('#preference-add').addEventListener('click',()=>editPreference());
  $('#preferences-enabled').addEventListener('change',event=>safe(()=>changePreference({
    action:'master',enabled:event.target.checked
  })));
  installDropdowns();
  installMotion();
  for (const item of $$('[data-view]')) item.addEventListener('click',()=>show(item.dataset.view));
  for (const item of $$('[data-kind]')) item.addEventListener('click',()=>{
    state.libraryKind=item.dataset.kind;state.offset=0;safe(renderLibrary);
  });
  $('#compose-form').addEventListener('submit',(event)=>{event.preventDefault();safe(()=>optimize());});
  $('#refine-form').addEventListener('submit',(event)=>{event.preventDefault();safe(()=>optimize(true));});
  $('#example').addEventListener('click',()=>{
    clearUploads('reference');
    $('#requirement').value='我想做个记账小工具，手机和电脑都能看。刷新别丢数据，自己用，不需要注册。';
    $('#requirement').focus();
    queueSkillPreview();
  });
  $('#copy-bridge').addEventListener('click',()=>safe(copyBridge));
  $('#copy-prompt').addEventListener('click',()=>safe(()=>copy(state.result?.compiled_prompt)));
  $('#retry-optimize').addEventListener('click',()=>safe(()=>optimize()));
  $('#cancel-optimize').addEventListener('click',()=>cancelActiveOptimization());
  for (const [selector,kind] of [['#save-favorite','favorite'],['#save-template','template']]) {
    $(selector).addEventListener('click',()=>{
      const result=state.result;
      if (result) editEntry(kind,{title:result.requirement.slice(0,64),body:result.compiled_prompt,
        draft:{requirement:result.requirement,target:normalizeTarget(result.target),optimization:result.optimization}});
    });
  }
  for (const [selector,event] of [['#kb-query','input'],['#kb-category','change']]) {
    $(selector).addEventListener(event,()=>{
      state.kbOffset=0;state.selectedKb=null;safe(renderKb);
    });
  }
  $('#import-kb').addEventListener('click',()=>$('#kb-file').click());
  $('#kb-file').addEventListener('change',()=>{
    const file=$('#kb-file').files[0];
    $('#kb-file').value='';
    if (!file) return;
    safe(async ()=>{
      if (file.size>30*1024*1024) throw new Error('知识包文件太大。');
      let packageData;
      try { packageData=JSON.parse((await file.text()).replace(/^\ufeff/,'')); }
      catch { throw new Error('知识包 JSON 文件损坏。'); }
      async function importKnowledge(verify) {
        toast(verify?'正在核验官方归档…':'正在导入本地索引…');
        const result=await api('kb/import',{pack:packageData,verify});
        closeDialog();
        toast('已保存 '+result.added+' 条知识更新');
        await renderKb();
      }
      openDialog('导入知识包',el('p',{},'离线导入会标为待核验。可主动联网对照官方固定版本更新 pstack 原文。两种方式均保留个人笔记。'),
        el('div',{class:'actions'},button('离线导入索引',()=>importKnowledge(false)),
          button('联网核验并导入',()=>importKnowledge(true),'primary')));
    });
  });
  $('#library-query').addEventListener('input',()=>{state.offset=0;safe(renderLibrary);});
  $('#new-template').addEventListener('click',()=>editEntry('template'));
  $('#open-search').addEventListener('click',()=>safe(openSearch));
  document.addEventListener('keydown',(event)=>{
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='k') {
      event.preventDefault();safe(openSearch);
    }
  });
  $('#ai-provider').addEventListener('change',()=>{
    if (formProvider) drafts[formProvider]=profileDraft();
    showProfile(state.settings,$('#ai-provider').value);
  });
  $('#ai-thinking').addEventListener('change',()=>configureEffort(formProvider,$('#ai-effort').value));
  $('#ai-model').addEventListener('change',()=>configureEffort(formProvider,$('#ai-effort').value));
  for (const type of ['input','change']) $('#settings-form').addEventListener(type,()=>{++settingsEdits;});
  $('#settings-form').addEventListener('submit',(event)=>{
    event.preventDefault();
    safe(async ()=>{
      const provider=$('#ai-provider').value;
      const fields=profileDraft();
      if (!modelEfforts[provider]) delete fields.effort;
      await api('settings',{provider,enabled:$('#ai-enabled').checked,...fields,key:$('#key-field').hidden?'':$('#ai-key').value});
      delete drafts[provider];
      await loadSettings();
      toast('设置已保存');
    });
  });
  $('#detect-cli').addEventListener('click',()=>safe(async ()=>{
    const provider=$('#ai-provider').value;
    const detection=await api('model/detect',{provider,cli_path:$('#ai-cli-path').value});
    if ($('#ai-provider').value!==provider) return;
    $('#ai-cli-path').value=detection.path;
    toast('已定位 '+detection.version+(detection.isolated?'，请保存':'，全局扩展使生成不可用'));
  }));
  $('#test-model').addEventListener('click',()=>safe(testModel));
  $('#antigravity-login').addEventListener('click',()=>safe(async ()=>{
    const config=await savedSelection();
    const value=await api('model/antigravity-login',{...destination(config),confirmed:true});
    toast(value.status);
  }));
  $('#list-models').addEventListener('click',()=>safe(refreshModels));
  $('#clear-key').addEventListener('click',()=>confirmDialog('清除保存的 API 密钥',
    '清除后如需重新接入，请再次填写。','确认清除',async ()=>{
      await api('secrets/clear',{});
      return async ()=>{await loadSettings();toast('密钥已清除');};
    }));
  $('#export').addEventListener('click',()=>safe(async ()=>backupDownload(await api('backup'))));
  $('#import').addEventListener('click',()=>$('#backup-file').click());
  $('#backup-file').addEventListener('change',()=>{
    const file=$('#backup-file').files[0];
    $('#backup-file').value='';
    if (file) safe(()=>importFile(file));
  });
}

async function start() {
  const [providers,config]=await Promise.all([api('providers'),api('settings')]);
  state.targets=providers.targets || {};
  $('#tool').append(...Object.entries(state.targets).map(([value,label])=>el('option',{value},label)));
  $('#tool').value=normalizeTarget($('#tool').value);
  state.settings=config;
  installOptimization(providers);
  events();
  show('generator');
  status();
  window.xvReady=true;
  setInterval(()=>{void api('heartbeat',{}).catch(()=>{});},3500);
}

safe(start);
