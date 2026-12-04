import {previewCard, openPerson} from './people.js';
const $ = id => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
let sessions = [], sid = null, selectedDay = null, kind = 'all', offset = 0, listVersion = 0, detailVersion = 0;
let mutationPending = false;
let imageSending=false, currentTheme='sage', themeSaving=false;
let writeTasks=[], shareTasks=[], writingTimer, writingLoading=false, writingTarget=null;
const watchedWrites=new Set();
let followWrite=null;
let maintenancePending = false;
let settingsSid = null, settingsDirty = false, settingsSaving = false, settingsSwitching = false;
let adjacentDays = {previous_day:null, next_day:null}, diaryLoading = false;
const knownDays = new Set();
const defaultReading = {font:'wenkai', font_size:18, line_height:2, letter_spacing:.035, paragraph_gap:.9, width:'comfortable'};
let reading = {...defaultReading}, readingSaving = false;
function applyReading(settings) {
  reading = {...defaultReading, ...settings};
  document.body.dataset.readingFont = reading.font;
  document.body.dataset.readingWidth = reading.width;
  for (const [key, value] of Object.entries(reading)) {
    $('reading-form').elements.namedItem(key).value = value;
  }
  const style = document.documentElement.style;
  style.setProperty('--diary-size', `${reading.font_size}px`);
  style.setProperty('--diary-leading', reading.line_height);
  style.setProperty('--diary-tracking', `${reading.letter_spacing}em`);
  style.setProperty('--diary-paragraph-gap', `${reading.paragraph_gap}em`);
  $('reading-font-size').textContent = `${reading.font_size} px`;
  $('reading-line-height').textContent = `${Number(reading.line_height).toFixed(1)} 倍`;
  $('reading-letter-spacing').textContent = `${Number(reading.letter_spacing).toFixed(3)} em`;
  $('reading-paragraph-gap').textContent = `${Number(reading.paragraph_gap).toFixed(1)} em`;
}
function renderDiaryText(text) {
  $('body').replaceChildren();
  for (const part of text.replace(/\r\n/g, '\n').trim().split(/\n[ \t]*\n+/)) {
    if (!part.trim()) continue;
    $('body').append(element('p', part, 'diary-paragraph'));
  }
}
function notice(text, error = false) { $('notice').textContent = text; $('notice').title = text; $('notice').classList.toggle('error', error); }
function toast(type, title, message = '') {
  const card = element('div', '', `toast toast-${type}`);
  const icon = element('span', type === 'success' ? '✓' : type === 'error' ? '!' : 'i', 'toast-icon');
  icon.setAttribute('aria-hidden', 'true');
  const content = element('div', '', 'toast-content');
  content.append(element('strong', title));
  if (message) content.append(element('p', message));
  const close = element('button', '×', 'toast-close');
  close.setAttribute('aria-label', '关闭提示'); close.type = 'button';
  const dismiss = () => { clearTimeout(timer); card.remove(); };
  close.onclick = dismiss;
  card.append(icon, content, close);
  card.dataset.feedback = type;
  $('toasts').append(card);
  while ($('toasts').children.length > 3) $('toasts').firstElementChild.remove();
  let timer = setTimeout(dismiss, type === 'error' ? 10000 : 6000);
  card.onpointerenter = () => clearTimeout(timer);
  card.onpointerleave = () => { clearTimeout(timer); timer = setTimeout(dismiss, 6000); };
}
function syncControls() {
  for (const name of ['write', 'write-today', 'write-date', 'share-image', 'download', 'delete']) {
    const button = $(name);
    button.disabled = mutationPending || diaryLoading || Boolean(button.dataset.busy) || !sid || (['write','share-image','download','delete'].includes(name) && !selectedDay) || (name === 'share-image' && imageSending) || (['share-image','delete'].includes(name) && shareTasks.some(job => job.sid===sid && job.day===selectedDay && ['queued','running'].includes(job.state))) || (name === 'write-date' && !$('action-day').value) || (['write','write-date','write-today','delete'].includes(name) && writeTasks.some(job => job.sid===sid && ['queued','running'].includes(job.state)));
  }
  $('write').hidden = !selectedDay;
  if (!$('write').dataset.busy) $('write').textContent = '更新日记';
  if (!$('write-date').dataset.busy) $('write-date').textContent = knownDays.has($('action-day').value) ? '更新这一天' : '写这一天';
  $('action-day').disabled = mutationPending;
  $('diary-pagination').hidden = !selectedDay;
  for (const [button, key] of [['previous-diary', 'previous_day'], ['next-diary', 'next_day']]) {
    $(button).disabled = mutationPending || diaryLoading || Boolean($(button).dataset.busy) || !selectedDay || !adjacentDays[key];
  }
  $('settings-toggle').disabled = !sid || settingsSaving || settingsSwitching;
}
async function run(fn, button = null, pending = '') {
  if (button?.dataset.busy) return;
  const originalText = button?.textContent, wasDisabled = button?.disabled;
  if (button) {
    button.dataset.busy = 'true'; button.disabled = true;
    button.classList.remove('is-success', 'is-error');
    button.classList.add('is-busy'); button.setAttribute('aria-busy', 'true');
    if (pending) button.textContent = pending;
  }
  try {
    const result = await fn();
    if (button && result !== false) button.classList.add('is-success');
    return result;
  } catch (e) {
    const message = e.message || String(e);
    notice(message, true); toast('error', '操作未完成', message);
    if (button) button.classList.add('is-error');
  } finally {
    if (button) {
      delete button.dataset.busy;
      button.classList.remove('is-busy'); button.removeAttribute('aria-busy');
      if (pending) button.textContent = originalText;
      button.disabled = wasDisabled;
      setTimeout(() => button.classList.remove('is-success', 'is-error'), 1800);
    }
    syncControls();
  }
}
function element(tag, text, className) { const el = document.createElement(tag); el.textContent = text; if (className) el.className = className; return el; }
function current() { return sessions.find(s => s.id === sid); }
function label(s) { return s.settings.label || s.name; }
let confirmationResolver = null;
const smallWindow = window.matchMedia('(max-width: 760px)');
function positionShelf() {
  if (smallWindow.matches) $('diary-shelf').style.top=`${Math.max(12,Math.min(document.querySelector('.reader-navigation').getBoundingClientRect().bottom+10,window.innerHeight-220))}px`;
  else $('diary-shelf').style.removeProperty('top');
}
function setShelf(open) {
  positionShelf();
  $('diary-shelf').hidden = !open;
  document.body.classList.toggle('shelf-hidden', !open);
  $('shelf-toggle').setAttribute('aria-expanded', String(open));
  $('shelf-toggle').textContent = open ? '收起书架' : '展开书架';
  $('shelf-scrim').hidden = !open || !smallWindow.matches;
}
setShelf(!smallWindow.matches);
smallWindow.addEventListener('change', () => setShelf(!smallWindow.matches));
window.addEventListener('resize',positionShelf);
window.addEventListener('scroll',() => { if (smallWindow.matches && !$('diary-shelf').hidden) positionShelf(); },{passive:true});
$('shelf-toggle').onclick = () => setShelf($('diary-shelf').hidden);
$('shelf-scrim').onclick = () => setShelf(false);
document.addEventListener('click', event => {
  if (!$('theme-picker').contains(event.target)) $('theme-picker').open=false;
  if (!$('session-picker').contains(event.target)) $('session-picker').open = false;
  if (!$('reading-picker').contains(event.target)) $('reading-picker').open = false;
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || $('confirmation-dialog').open || $('settings-dialog').open || $('person-dialog').open) return;
  $('theme-picker').open=false;
  $('session-picker').open = false;
  $('reading-picker').open = false;
  if (smallWindow.matches) setShelf(false);
});
function askConfirmation(title, message, acceptLabel = '确认', danger = false) {
  const dialog = $('confirmation-dialog');
  if (confirmationResolver) return Promise.resolve(false);
  $('confirmation-title').textContent = title;
  $('confirmation-message').textContent = message;
  $('confirmation-accept').textContent = acceptLabel;
  $('confirmation-accept').className = danger ? 'danger-confirm' : 'primary';
  dialog.returnValue = 'cancel';
  // HTML dialogs work inside AstrBot's sandbox. window.confirm() does not:
  // its iframe deliberately omits allow-modals.
  return new Promise((resolve, reject) => {
    confirmationResolver = resolve;
    try { dialog.showModal(); }
    catch (error) { confirmationResolver = null; reject(error); }
  });
}
$('confirmation-dialog').addEventListener('close', () => {
  const resolve = confirmationResolver;
  confirmationResolver = null;
  resolve?.($('confirmation-dialog').returnValue === 'confirm');
});
$('confirmation-close').onclick = () => $('confirmation-dialog').close('cancel');
function renderSessions() {
  const query = $('session-search').value.toLowerCase();
  const filtered = sessions.filter(s => (kind === 'all' || kind === s.kind) && `${label(s)} ${s.target}`.toLowerCase().includes(query));
  $('sessions').replaceChildren();
  for (const s of filtered) {
    const b = element('button', '', `item${s.id === sid ? ' selected' : ''}`);
    b.append(element('strong', label(s)), element('small', `${s.kind === 'group' ? '群聊' : '私聊'} · ${s.target}`));
    b.setAttribute('aria-pressed', String(s.id === sid));
    b.onclick = () => run(async () => { $('session-picker').open = false; $('search').value = ''; await selectSession(s.id); }, b); $('sessions').append(b);
  }
  if (!filtered.length) $('sessions').append(element('p', '暂无会话。在 QQ 群聊或私聊中发送消息后，点击刷新。', 'empty'));
}
async function refresh() {
  const data = await bridge.apiGet('sessions'); sessions = data.sessions;
  if (!$('action-day').value) $('action-day').value = data.today;
  $('action-day').max = data.today;
  renderSessions();
  if (sid && current()) await selectSession(sid);
  else if (sessions.length) await selectSession(sessions.find(session => session.id===data.writing_session)?.id || sessions[0].id);
  else notice('等待第一条聊天消息。');
}
async function selectSession(id) {
  if (id !== sid) knownDays.clear();
  if (id !== sid) { writeTasks=[]; shareTasks=[]; clearTimeout(writingTimer); $('write-progress').hidden=true; $('write-progress').open=false; }
  sid = id; selectedDay = null; offset = 0; detailVersion++;
  diaryLoading = false; adjacentDays = {previous_day:null, next_day:null};
  $('body').textContent = '正在读取日记…'; $('title').textContent = '日记书架'; $('profile-wrap').hidden = true;
  syncControls();
  $('session-title').textContent = label(current());
  $('current-session').textContent = `${current().kind === 'group' ? '群聊' : '私聊'} · ${label(current())}`;
  $('session-picker').querySelector('summary').title = `${label(current())} · ${current().target}`;
  renderSessions(); fillSettings(); await Promise.all([loadDiaries(true),loadJobs(),loadWriting()]);
}

function renderWriting() {
  $('write-progress').hidden=!writeTasks.length && !shareTasks.length;
  $('write-tasks').replaceChildren();
  const rows=[...writeTasks.map(job => ({...job,kind:'write'})),...shareTasks.map(job => ({...job,kind:'share'}))].sort((a,b) => Number(['queued','running'].includes(b.state))-Number(['queued','running'].includes(a.state)) || Date.parse(b.started)-Date.parse(a.started));
  const latest=rows[0];
  if (latest) {
    const status=(latest.kind==='share' ? {queued:'图片待发送',running:latest.stage==='sending' ? '正在发送图片' : '正在生成图片',done:'图片已发送',error:'图片发送失败',interrupted:'图片任务中断',unknown:'发送结果待核实'} : {queued:'排队中',running:'正在写作',done:'写作完成',skipped:'无需更新',error:'写作失败',interrupted:'写作中断'})[latest.state] || latest.state;
    $('write-progress').dataset.state=latest.state;
    $('writing-summary-title').textContent=`${latest.day} · ${status}`;
    $('writing-summary-message').textContent=latest.message;
    $('writing-summary-message').title=latest.message;
    $('writing-summary-bar').value=latest.percent || 0;
    $('writing-summary-percent').textContent=`${Math.round(latest.percent || 0)}%`;
    $('writing-summary-bar').hidden=false; $('writing-summary-percent').hidden=false;
  }
  const primaryCount=Math.max(1,rows.filter(job => ['queued','running'].includes(job.state)).length);
  let history;
  for (const [index,job] of rows.slice(0,10).entries()) {
    if (index===primaryCount) { history=document.createElement('details'); history.className='writing-history'; history.append(element('summary',`更早的任务结果（${Math.min(rows.length,10)-primaryCount}）`)); $('write-tasks').append(history); }
    const active=['queued','running'].includes(job.state);
    const card=element('div','',`write-task state-${job.state}`); card.dataset.kind=job.kind;
    const head=element('div','','section-head');
    const status=(job.kind==='share' ? {queued:'图片发送已提交',running:job.stage==='sending' ? '图片发送中' : '图片生成中',done:'图片发送成功',error:'图片发送失败',interrupted:'图片任务已中断',unknown:'发送结果待核实'} : {queued:'已提交 · 排队中',running:'写作进行中',done:'写作成功',skipped:'已完成 · 无需更新',error:'任务失败',interrupted:'任务已中断'})[job.state] || job.state;
    head.append(element('strong',`${job.day} · ${status}`));
    const seconds=Math.max(0,Math.floor(((job.finished ? Date.parse(job.finished) : Date.now())-Date.parse(job.started))/1000));
    head.append(element('small',`已用时 ${Math.floor(seconds/60)}分${seconds%60}秒`));
    const barWrap=element('div','','writing-meter'); const bar=document.createElement('progress'); bar.max=100; bar.value=job.percent || 0; bar.setAttribute('aria-label',`${job.day} ${job.kind==='share' ? '图片发送' : '写作'}阶段进度`); barWrap.append(bar,element('span',`${Math.round(job.percent || 0)}%`,'writing-percent'));
    const detail=element('p',job.message); detail.className='write-detail';
    const meta=element('small',job.kind==='share' ? `${job.destination || ''} · 已确认 ${job.sent || 0}/${job.total || '?'} 张 · 不调用模型${job.renderer==='light' ? ` · 轻量绘图${Number.isFinite(job.render_peak_mb) ? `进程峰值 ${job.render_peak_mb}MB` : ''}` : ''}${active ? ' · 阶段进度不代表剩余时间' : ''}` : `本次模型调用 ${job.calls || 0} 次 · 复用笔记 ${job.cache_hits || 0} 段${job.saved ? ' · 正文已保存' : ''}${active ? ' · 阶段进度不代表剩余时间' : ''}`);
    card.append(head,barWrap,detail,meta);
    const controls=element('div','','writing-actions');
    if (job.saved) { const button=element('button','查看日记'); button.onclick=() => run(async () => { $('write-progress').open=false; await openDay(job.day); $('title').scrollIntoView({block:'start'}); },button,'读取中…'); controls.append(button); }
    if (['error','interrupted','unknown'].includes(job.state)) { const button=element('button',job.kind==='share' ? '重新发送' : '重新写作'); button.onclick=() => run(() => job.kind==='share' ? submitShare(job.day) : action('write',job.day),button,'提交中…'); button.disabled=job.kind==='share' && shareTasks.some(item => item.day===job.day && ['queued','running'].includes(item.state)); controls.append(button); }
    card.append(controls); (index<primaryCount ? $('write-tasks') : history).append(card);
  }
}
async function loadWriting() {
  const target=sid;
  clearTimeout(writingTimer);
  if (!target || (writingLoading && writingTarget===target)) return;
  writingLoading=true; writingTarget=target;
  try {
    const data=await bridge.apiGet('writing',{sid:target});
    if (target!==sid) return;
    writeTasks=data.tasks || [];
    shareTasks=data.shares || [];
    $('writing-query').textContent='进度由服务器保存，关闭页面后仍会继续。';
    renderWriting(); syncControls();
    for (const job of [...writeTasks,...shareTasks.map(job => ({...job,kind:'share'}))]) {
      if (['queued','running'].includes(job.state)) { watchedWrites.add(job.id); continue; }
      if (!watchedWrites.delete(job.id)) continue;
      toast(['error','interrupted','unknown'].includes(job.state) ? 'error' : job.state==='skipped' ? 'info' : 'success', `${job.day} · ${job.kind==='share' ? job.state==='done' ? '日记图片发送成功' : job.state==='unknown' ? '发送结果待核实' : '图片发送未完成' : job.state==='done' ? '日记写作完成' : job.state==='skipped' ? '无需更新' : '写作未完成'}`,job.message);
      if (job.saved) {
        const previous=followWrite===job.id ? job.day : selectedDay || job.day;
        if (followWrite===job.id) { $('search').value=''; followWrite=null; }
        await loadDiaries(true);
        if (sid===target) await openDay(previous);
      }
    }
  } catch(error) {
    if (target===sid) { $('write-progress').hidden=false; $('writing-query').textContent=`进度暂时读取失败：${error.message}。后台可能仍在运行，将自动重试。`; $('writing-summary-title').textContent='进度暂时无法读取'; $('writing-summary-message').textContent='后台可能仍在运行，将自动重试；展开查看详情。'; }
  } finally {
    if (writingTarget===target) writingLoading=false;
    if (target===sid) writingTimer=setTimeout(() => { if (!document.hidden) loadWriting(); else writingTimer=setTimeout(loadWriting,15000); },[...writeTasks,...shareTasks].some(job => ['queued','running'].includes(job.state))?2000:15000);
  }
}
$('writing-refresh').onclick=() => run(loadWriting,$('writing-refresh'),'读取中…');
document.addEventListener('visibilitychange',() => { if (!document.hidden) loadWriting(); });
async function loadDiaries(reset = false) {
  const version = ++listVersion, target = sid;
  if (reset) { offset = 0; selectedDay = null; detailVersion++; $('profile-wrap').hidden = true; $('diaries').replaceChildren(); syncControls(); }
  const data = await bridge.apiGet('diaries', { sid: target, q: $('search').value, offset });
  if (version !== listVersion || sid !== target) return;
  for (const diary of data.diaries) {
    knownDays.add(diary.day);
    const b = element('button', '', 'item'); b.dataset.day = diary.day;
    const preview = diary.preview.replace(/\s+/g, ' ').trim();
    const shortPreview = Array.from(preview).slice(0, 90).join('');
    b.append(element('strong', diary.day), element('p', shortPreview + (Array.from(preview).length > 90 ? '…' : '')));
    b.setAttribute('aria-label', `${diary.day}，${shortPreview}`);
    b.onclick = () => run(async () => { $('write-progress').open=false; await selectDiary(diary.day); if (smallWindow.matches) { setShelf(false); $('title').scrollIntoView({block:'start'}); $('title').focus({preventScroll:true}); } }, b); $('diaries').append(b);
  }
  offset += data.diaries.length; $('count').textContent = `${offset} 篇已加载`;
  $('more').hidden = data.diaries.length < 50;
  if (reset && !data.diaries.length) {
    $('diaries').append(element('p', '还没有符合条件的日记。', 'empty'));
    $('body').textContent = '选择日期并点击顶部「写这一天」，或点击「写今天」，为这个会话留下一页。没有新消息时会自动跳过。';
    notice('该会话暂无符合条件的日记。');
  } else if (reset) await selectDiary(data.diaries[0].day);
}
async function selectDiary(day) {
  const version = ++detailVersion, target = sid;
  diaryLoading = true; syncControls();
  try {
    const diary = await bridge.apiGet('diary', { sid: target, day });
    if (version !== detailVersion || target !== sid) return;
    selectedDay = day; $('action-day').value = day; $('title').textContent = day;
    knownDays.add(day);
    renderDiaryText(diary.body); renderCurrentProfiles(diary);
    $('profile-wrap').hidden = false;
    adjacentDays = {previous_day:diary.previous_day || null, next_day:diary.next_day || null};
    $('previous-day').textContent = adjacentDays.previous_day || '没有更早的日记';
    $('next-day').textContent = adjacentDays.next_day || '已经是最新一篇';
    syncControls();
    document.querySelectorAll('#diaries .item').forEach(b => { b.classList.toggle('selected', b.dataset.day === day); b.setAttribute('aria-pressed', String(b.dataset.day === day)); });
    notice(`正在阅读 ${label(current())} · ${day}，更新于 ${diary.updated.slice(0, 16).replace('T', ' ')}（东八区）`);
  } finally {
    if (version === detailVersion) { diaryLoading = false; syncControls(); }
  }
}
function renderCurrentProfiles(diary) {
  $('profile').replaceChildren();
  const data=diary.current_profiles;
  if (!data) { $('profile').append(element('p','暂未读取到人物记忆，请刷新。','muted')); return; }
  for (const person of data.people) $('profile').append(previewCard(person, () => openPerson({bot:data.account,uid:person.uid,name:person.name})));
  if (!data.people.length) $('profile').append(element('p','未找到可确定 UID 的当日参与者。','muted'));
  if (data.total>data.people.length) $('profile').append(element('p',`本日共 ${data.total} 位参与者，更多人物可在人物记忆页按UID查询。`,'muted'));
}
async function refreshCurrentProfiles() {
  if (!sid || !selectedDay) return;
  const target = sid, day = selectedDay, version = detailVersion;
  const diary = await bridge.apiGet('diary', {sid:target,day});
  if (sid === target && selectedDay === day && version === detailVersion) renderCurrentProfiles(diary);
}
$('profile-refresh').onclick = () => run(refreshCurrentProfiles, $('profile-refresh'), '读取中…');
window.addEventListener('person-memory-changed', () => run(refreshCurrentProfiles));
function fillSettings() {
  const form = $('settings-form');
  const session = settingsCurrent() || current();
  for (const [key, value] of Object.entries(session.settings)) {
    const input = form.elements.namedItem(key); if (!input) continue;
    if (input.type === 'checkbox') input.checked = value; else input.value = value;
  }
  form.elements.namedItem('auto_share').checked = Boolean(session.settings.auto_share);
  settingsDirty = false;
}
async function loadJobs(target = settingsSid || sid) {
  const data = await bridge.apiGet('jobs', { sid: target });
  if (target !== (settingsSid || sid)) return;
  $('jobs').replaceChildren();
  for (const job of data.jobs) {
    let detail = job.detail;
    if (['share','image_share','diary_write'].includes(job.kind)) { try { detail = JSON.parse(detail).message; } catch {} }
    $('jobs').append(element('div', `${job.day} · ${['share','image_share'].includes(job.kind) ? '日记图片分享' : job.kind==='diary_write' ? '日记写作' : job.kind} · ${job.state}\n${detail || ''}`, 'job'));
  }
  if (!data.jobs.length) $('jobs').append(element('p', '暂无任务记录。'));
}
async function action(name, requestedDay = null) {
  if (mutationPending) return false;
  if (!sid) throw new Error('请先选择会话。');
  let day = name === 'delete' ? selectedDay : requestedDay || selectedDay;
  if (!day) throw new Error('请选择日期。');
  if (name === 'delete' && !(await askConfirmation('删除这篇日记？', `彻底删除 ${label(current())} 的 ${day} 日记、画像和当天本插件聊天记录。\n已发到 QQ 的文件、消息或动态需另外删除。`, '确认删除', true))) return false;
  const target = sid, sessionName = label(current());
  mutationPending = true; syncControls();
  notice('正在处理，请稍候…');
  try {
    if (day === 'today') {
      const clock = await bridge.apiGet('sessions');
      day = clock.today;
      if (sid === target) { $('action-day').value = day; $('action-day').max = day; }
    }
    const data = await bridge.apiPost('action', { sid: target, action: name, day });
    if (name==='write' && data.accepted) {
      watchedWrites.add(data.task.id); followWrite=data.task.id;
      if (sid===target) { writeTasks=[data.task,...writeTasks.filter(job => job.id!==data.task.id && job.day!==day)]; renderWriting(); await loadWriting(); notice(data.message); }
      toast('info','写作任务已提交',`${sessionName} · ${day}，可关闭页面后回来查看进度。`);
      return true;
    }
    const skipped = /没有|不生成|跳过|保留已有|待核实|结果未知|已发布或/.test(data.message || '');
    const title = skipped ? '本次未执行新操作' : name === 'write' ? (knownDays.has(day) ? '日记更新成功' : '日记写作成功') : '日记删除成功';
    toast(skipped ? 'info' : 'success', title, `${sessionName} · ${day}\n${data.message}`);
    if (sid === target) {
      try {
        if (name === 'delete') knownDays.delete(day);
        if (name === 'write') $('search').value = '';
        await loadDiaries(true);
        if (name === 'write') await openDay(day);
        await loadJobs(); notice(data.message);
      }
      catch (e) {
        notice(`操作已完成，但列表刷新失败：${e.message}`, true);
        toast('error', '列表刷新失败', '操作结果已确认，请点击刷新查看最新内容。');
      }
    }
    return !skipped;
  } finally {
    mutationPending = false; syncControls();
  }
}
$('refresh').onclick = () => run(async () => { await refresh(); toast('success', '列表已刷新'); }, $('refresh'), '刷新中…');
$('session-search').oninput = renderSessions;
document.querySelectorAll('[data-kind]').forEach(b => b.onclick = () => {
  kind = b.dataset.kind; document.querySelectorAll('[data-kind]').forEach(x => { x.classList.toggle('active', x === b); x.setAttribute('aria-pressed', String(x === b)); }); renderSessions();
});
let searchTimer;
$('search').oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => sid && run(() => loadDiaries(true)), 250); };
$('more').onclick = () => run(() => loadDiaries(), $('more'), '加载中…');
async function openDay(day) {
  const target = sid, version = detailVersion + 1;
  try { await selectDiary(day); }
  catch (error) {
    if (sid !== target || detailVersion !== version) return;
    if (!/没有该天的日记|还没有日记/.test(error.message)) throw error;
    selectedDay = null; knownDays.delete(day); $('action-day').value = day; $('title').textContent = day;
    $('body').textContent = '这一天还没有日记，可以点击顶部「写这一天」生成。';
    $('profile-wrap').hidden = true; syncControls();
    notice(`${day} 还没有日记。`);
    document.querySelectorAll('#diaries .item').forEach(b => { b.classList.remove('selected'); b.setAttribute('aria-pressed', 'false'); });
  }
}
$('action-day').oninput = syncControls;
$('jump-date').onclick = () => run(async () => {
  if (!sid) throw new Error('请先选择会话。');
  const day = $('action-day').value;
  if (!day) throw new Error('请选择日期。');
  $('write-progress').open=false;
  await openDay(day);
  if (smallWindow.matches) setShelf(false);
}, $('jump-date'), '读取中…');
for (const name of ['write', 'delete']) $(name).onclick = () => run(() => action(name), $(name), { write: '正在写日记…', delete: '正在删除…', publish: '正在发布…' }[name]);
$('write-today').onclick = () => run(() => action('write','today'), $('write-today'), '正在写今天…');
$('write-date').onclick = () => run(async () => {
  if (!$('action-day').value) throw new Error('请选择要写作的日期。');
  if (!$('action-day').reportValidity()) return false;
  return action('write', $('action-day').value);
}, $('write-date'), '正在写作…');
$('download').onclick = () => run(async () => {
  const target = sid, day = selectedDay;
  await bridge.download('export', { sid: target, day }, `${day}.txt`);
  notice(`${day}.txt 下载已开始。`); toast('success', '下载已开始', `${day}.txt`);
}, $('download'), '准备文件…');
async function submitShare(day=selectedDay) {
  if (imageSending || !sid || !day) return false;
  const target=sid;
  if (shareTasks.some(job => job.day===day && ['queued','running'].includes(job.state))) return false;
  const prior=shareTasks.find(job => job.day===day);
  if ((prior?.sent>0 || prior?.state==='unknown') && !await askConfirmation('重新发送整篇日记？','之前的任务已发送过图片，或发送结果待核实。请先检查 QQ 会话；继续会从第一张重新发送。','确认重新发送')) return false;
  if (target!==sid) return false;
  imageSending=true; syncControls();
  try {
    const result=await bridge.apiPost('action',{sid:target,day,action:'share'});
    if (result.accepted) {
      watchedWrites.add(result.task.id);
      if (sid===target) { shareTasks=[result.task,...shareTasks.filter(job => job.day!==day)]; renderWriting(); syncControls(); notice(result.message); await loadWriting(); }
      toast('info','图片发送任务已提交','后台将生成并发送图片，可关闭页面后回来查看。');
    } else { toast('success','日记图片发送成功',result.message); }
  } catch(error) {
    if (sid===target) await loadWriting();
    throw error;
  } finally { imageSending=false; syncControls(); }
}
$('share-image').onclick=() => run(() => submitShare(),$('share-image'),'提交中…');
for (const [button, key] of [['previous-diary', 'previous_day'], ['next-diary', 'next_day']]) {
  $(button).onclick = () => run(async () => {
    if (diaryLoading || mutationPending || !adjacentDays[key]) return false;
    $('write-progress').open=false;
    await selectDiary(adjacentDays[key]);
    if (smallWindow.matches) setShelf(false);
    $('title').scrollIntoView({block:'start'}); $('title').focus({preventScroll:true});
  }, $(button));
}
function settingsStatus(message, error = false) {
  $('settings-status').hidden = !message;
  $('settings-status').textContent = message;
  $('settings-status').classList.toggle('error', error);
}
function settingsCurrent() { return sessions.find(s => s.id === settingsSid); }
function renderSettingsSessions() {
  const query = $('automation-search').value.trim().toLowerCase();
  $('automation-select').replaceChildren();
  for (const kind of ['group', 'private']) {
    const group = document.createElement('optgroup'); group.label = kind === 'group' ? '群聊' : '私聊';
    for (const s of sessions.filter(s => s.kind === kind && (s.id === settingsSid || `${label(s)} ${s.target}`.toLowerCase().includes(query)))) {
      const option = element('option', `${label(s)} · ${s.target}`); option.value = s.id; group.append(option);
    }
    if (group.children.length) $('automation-select').append(group);
  }
  $('automation-select').value = settingsSid;
}
function updateSettingsHeading() {
  const s = settingsCurrent();
  $('automation-session').textContent = `${s.kind === 'group' ? '群聊' : '私聊'} · ${label(s)} · ${s.target}`;
  renderSettingsSessions();
}
function settingsBusy() {
  const busy = settingsSaving || settingsSwitching;
  $('automation-select').disabled = busy; $('automation-search').disabled = busy;
  for (const input of $('settings-form').elements) input.disabled = busy;
  syncControls();
}
$('settings-form').addEventListener('input', () => { settingsDirty = true; });
$('automation-search').oninput = renderSettingsSessions;
$('automation-select').onchange = () => run(async () => {
  const target = $('automation-select').value;
  if (settingsSaving || settingsSwitching || !target || target === settingsSid) return;
  settingsSwitching = true; settingsBusy();
  try {
    if (settingsDirty && !(await askConfirmation('切换会话？', '当前会话有尚未保存的自动化设置。切换会放弃这些修改；如需保留，请取消并先保存。', '放弃修改并切换'))) {
      $('automation-select').value = settingsSid; return false;
    }
    settingsSid = target; fillSettings(); updateSettingsHeading(); settingsStatus('');
    $('jobs').textContent = '正在读取任务记录…';
    await loadJobs(target);
  } finally { settingsSwitching = false; settingsBusy(); }
});
$('settings-toggle').onclick = () => run(async () => {
  if (!sid) throw new Error('请先选择会话。');
  settingsSid = sid; $('automation-search').value = '';
  fillSettings(); settingsStatus('');
  updateSettingsHeading();
  $('settings-dialog').showModal(); document.body.classList.add('settings-open');
  $('settings-dialog').append($('toasts'));
  $('settings-toggle').classList.add('active');
  $('settings-toggle').setAttribute('aria-expanded', 'true');
  await loadJobs(settingsSid);
});
$('settings-close').onclick = () => $('settings-dialog').close();
$('settings-dialog').addEventListener('close', () => {
  document.body.classList.remove('settings-open');
  document.body.append($('toasts'));
  $('settings-toggle').classList.remove('active');
  $('settings-toggle').setAttribute('aria-expanded', 'false');
  settingsSid = null;
});
$('settings-form').onsubmit = e => { e.preventDefault(); run(async () => {
  if (settingsSaving || settingsSwitching) return false;
  settingsSaving = true; settingsBusy();
  try {
    if (!settingsSid) throw new Error('请先选择会话。');
    const target = settingsSid, sessionName = label(settingsCurrent()), settings = {};
    settingsStatus('正在保存…');
    for (const input of $('settings-form').elements) {
      if (!input.name) continue;
      settings[input.name] = input.type === 'checkbox' ? input.checked : ['publish_every', 'qzone_right'].includes(input.name) ? Number(input.value) : input.value;
    }
    const saved = await bridge.apiPost('settings', { sid: target, settings });
    const s = sessions.find(s => s.id === target); if (s) s.settings = saved;
    renderSessions(); notice(`${sessionName} 的自动化设置已保存。`);
    if (settingsSid === target) { settingsDirty = false; updateSettingsHeading(); }
    $('current-session').textContent = `${current().kind === 'group' ? '群聊' : '私聊'} · ${label(current())}`;
    $('session-title').textContent = label(current());
    settingsStatus('✓ 设置保存成功，下次自动任务将使用这些设置。');
    toast('success', '设置保存成功', sessionName);
  } catch (error) { settingsStatus(`保存失败：${error.message}`, true); throw error; }
  finally { settingsSaving = false; settingsBusy(); }
}, $('settings-form').querySelector('button[type="submit"]'), '正在保存…'); };
document.addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  button.classList.add('is-clicked');
  setTimeout(() => button.classList.remove('is-clicked'), 200);
}, true);
window.DiaryUI = {run, toast, askConfirmation};
const themes=[['sage','青苔纸笺','#eef3e8','#fffefa','#35746a'],['peach','杏桃暖笺','#fff0e7','#fffaf4','#9b5d4c'],['blue','雾蓝晴空','#eaf1f9','#fbfdff','#476f9c'],['lavender','暮紫花信','#f1eaf8','#fefbff','#7b5a9e'],['midnight','午夜星灯','#18212d','#253142','#a6c5e6']];
function applyTheme(value) {
  currentTheme=themes.some(theme => theme[0]===value) ? value : 'sage';
  document.body.dataset.theme=currentTheme;
  document.querySelectorAll('[data-theme-choice]').forEach(button => { const active=button.dataset.themeChoice===currentTheme; button.setAttribute('aria-pressed',String(active)); button.classList.toggle('selected',active); });
}
for (const [id,name,bg,paper,accent] of themes) {
  const button=element('button','','theme-option'); button.type='button'; button.dataset.themeChoice=id;
  const colors=element('span','','theme-swatches'); colors.setAttribute('aria-hidden','true');
  for (const color of [bg,paper,accent]) { const swatch=element('i',''); swatch.style.backgroundColor=color; colors.append(swatch); }
  button.append(colors,element('span',name),element('span','✓','theme-check'));
  button.onclick=() => run(async () => {
    if (themeSaving) return false;
    const previous=currentTheme; themeSaving=true; applyTheme(id);
    document.querySelectorAll('[data-theme-choice]').forEach(el => { el.disabled=true; });
    $('theme-status').textContent='正在保存配色…';
    try {
      const saved=await bridge.apiPost('appearance',{theme:id}); applyTheme(saved.theme);
      $('theme-status').textContent='✓ 配色已保存'; toast('success','主题已切换',name);
    } catch(error) { applyTheme(previous); $('theme-status').textContent='保存失败，已恢复原配色，请重试。'; throw error; }
    finally { themeSaving=false; document.querySelectorAll('[data-theme-choice]').forEach(el => { el.disabled=false; }); }
  },button);
  $('theme-options').append(button);
}
applyTheme('sage');
syncControls();
applyReading(defaultReading);
$('reading-form').oninput = () => {
  const next = {};
  for (const key of Object.keys(defaultReading)) {
    const input = $('reading-form').elements.namedItem(key);
    next[key] = input.type === 'range' ? Number(input.value) : input.value;
  }
  applyReading(next);
};
async function saveReading(settings) {
  if (readingSaving) return false;
  readingSaving = true;
  try {
    const saved = await bridge.apiPost('reading', settings);
    applyReading(saved); toast('success', '阅读排版已保存');
  } finally { readingSaving = false; }
}
$('reading-form').onsubmit = event => { event.preventDefault(); run(() => saveReading({...reading}), $('reading-save'), '正在保存…'); };
$('reading-reset').onclick = () => run(() => saveReading({...defaultReading}), $('reading-reset'), '正在恢复…');
await run(async () => {
  if (!bridge) throw new Error('请从 AstrBot WebUI → 插件详情 → 日记管理打开此页面。');
  await bridge.ready();
  try { applyTheme((await bridge.apiGet('appearance')).theme); }
  catch { $('theme-status').textContent='暂未读取到主题，使用默认配色。'; }
  try { applyReading(await bridge.apiGet('reading')); }
  catch { toast('info', '使用默认阅读排版', '暂未读取到已保存的偏好，可在排版面板重新保存。'); }
  await refresh();
});

function bytes(value) {
  const n = Number(value) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}
function maintenanceButtons(disabled) {
  $('maintenance-panel').querySelectorAll('button,input').forEach(el => { el.disabled = disabled; });
}
async function loadMaintenance() {
  const data = await bridge.apiGet('maintenance');
  if (data.busy) { $('maintenance-result').textContent = data.busy; return; }
  $('storage-stats').replaceChildren();
  for (const [title, value] of [
    ['数据库', bytes(data.database_bytes)], ['数据库写入日志 WAL', bytes(data.wal_bytes)],
    ['日记 TXT', bytes(data.txt_bytes)], ['备份占用', bytes(data.backups.reduce((sum, b) => sum + b.bytes, 0))],
    ['日记 / 原始消息', `${data.counts.diaries} 篇 / ${data.counts.messages} 条`],
    ...(data.migration_backup_bytes ? [['升级前 SQLite 副本', bytes(data.migration_backup_bytes)]] : []),
  ]) {
    const card = element('div', title, 'stat'); card.append(element('strong', value)); $('storage-stats').append(card);
  }
  const form = $('maintenance-form');
  for (const [key, value] of Object.entries(data.settings)) {
    const input = form.elements.namedItem(key); if (!input) continue;
    if (input.type === 'checkbox') input.checked = value; else input.value = value;
  }
  const cleaned = data.last_cleanup;
  $('maintenance-result').textContent = data.error ? `上次维护失败：${data.error}` : cleaned ? `上次清理：${cleaned.at.slice(0, 16).replace('T', ' ')}（东八区），清理 ${cleaned.deleted} 条，保护未写成日记的聊天 ${cleaned.protected} 条。` : '日记与画像不会因过期清理而删除。';
  $('backup-list').replaceChildren();
  for (const backup of data.backups) {
    const row = element('div', '', 'backup-row'), info = element('div', '', 'backup-info'), buttons = element('div', '', 'backup-buttons');
    info.append(element('strong', backup.name), element('p', `${bytes(backup.bytes)} · ${new Date(backup.modified * 1000).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai'})}（东八区）`));
    for (const [action, label] of [['verify', '校验'], ['download', '下载'], ['restore', '恢复'], ['delete', '删除']]) {
      const button = element('button', label, action === 'delete' ? 'danger' : ''); button.dataset.backupAction = action;
      button.onclick = () => run(() => backupAction(action, backup.name), button, action === 'download' ? '准备中…' : '处理中…');
      buttons.append(button);
    }
    row.append(info, buttons); $('backup-list').append(row);
  }
  if (!data.backups.length) $('backup-list').append(element('p', '暂无备份。点击“立即备份”创建第一份。', 'empty'));
}
async function maintenanceAction(action, extra = {}) {
  if (maintenancePending) return false;
  maintenancePending = true; maintenanceButtons(true);
  $('maintenance-result').textContent = {backup:'正在创建并校验一致性备份…', cleanup:'正在备份并清理过期聊天…', compact:'正在备份并整理空间，请勿关闭服务…', restore:'正在等待写作任务完成、保存恢复前副本并恢复全部会话…', verify:'正在检查校验码及数据库完整性…'}[action] || '正在处理…';
  try {
    const data = await bridge.apiPost('maintenance/action', {action, ...extra});
    let message = {backup:'备份创建成功', cleanup:'过期聊天清理完成', compact:'空间整理完成', restore:'全部会话数据恢复成功', verify:'备份完整性校验通过', delete:'备份已删除', settings:'维护设置已保存'}[action];
    if (action === 'cleanup') message += `：清理 ${data.result.deleted} 条，保护 ${data.result.protected} 条`;
    if (action === 'restore') {
      sid = null; selectedDay = null;
      await refresh();
      message += `，恢复前备份：${data.result.safety}`;
    }
    toast('success', message); notice(message);
    try { await loadMaintenance(); }
    catch (e) { $('maintenance-result').textContent = `操作已完成，但状态刷新失败：${e.message}`; }
  } catch (e) {
    $('maintenance-result').textContent = `维护操作未完成：${e.message}`;
    throw e;
  } finally { maintenancePending = false; maintenanceButtons(false); }
}
async function backupAction(action, name) {
  if (action === 'download') {
    await bridge.download('maintenance/download', {name}, name);
    toast('success', '备份下载已开始'); return;
  }
  if (action === 'restore' && !(await askConfirmation('恢复这份备份？', `${name}\n\n这会替换全部群聊和私聊的日记、画像、聊天记录及设置。系统会先保存当前数据备份，保留已发动态的防重复标记。恢复期间新消息会等待。`, '确认恢复', true))) return false;
  if (action === 'delete' && !(await askConfirmation('删除这份备份？', `${name}\n\n只删除该备份文件，不影响当前日记。`, '确认删除', true))) return false;
  return maintenanceAction(action, {name, confirmed: action === 'restore'});
}
$('maintenance-toggle').onclick = () => run(async () => {
  const opened = $('maintenance-panel').hidden;
  $('maintenance-panel').hidden = !opened;
  $('maintenance-toggle').classList.toggle('active', opened);
  $('maintenance-toggle').setAttribute('aria-expanded', String(opened));
  if (opened) await loadMaintenance();
});
$('maintenance-refresh').onclick = () => run(loadMaintenance, $('maintenance-refresh'), '读取中…');
$('backup-now').onclick = () => run(() => maintenanceAction('backup'), $('backup-now'), '正在备份…');
$('cleanup-now').onclick = () => run(async () => {
  if (!(await askConfirmation('清理过期原始聊天？', '按当前保留策略清理过期原始聊天。日记和画像保留，清理前会先保存安全备份。', '确认清理', true))) return false;
  return maintenanceAction('cleanup');
}, $('cleanup-now'), '正在清理…');
$('compact-now').onclick = () => run(() => maintenanceAction('compact'), $('compact-now'), '正在整理…');
$('maintenance-form').onsubmit = event => { event.preventDefault(); run(async () => {
  const settings = {};
  for (const input of $('maintenance-form').elements) {
    if (!input.name) continue;
    settings[input.name] = input.type === 'checkbox' ? input.checked : input.type === 'number' ? Number(input.value) : input.value;
  }
  return maintenanceAction('settings', {settings});
}, $('maintenance-form').querySelector('button[type=submit]'), '正在保存…'); };
$('backup-import').onclick = () => run(async () => {
  const file = $('backup-file').files[0];
  if (!file) throw Error('请先选择备份 ZIP 文件。');
  if (maintenancePending) return false;
  maintenancePending = true; maintenanceButtons(true);
  try {
    await bridge.upload('maintenance/import', file);
    toast('success', '备份导入并校验成功', '可在列表中恢复；导入本身不会替换当前数据。');
    $('backup-file').value = ''; await loadMaintenance();
  } finally { maintenancePending = false; maintenanceButtons(false); }
}, $('backup-import'), '正在导入…');
