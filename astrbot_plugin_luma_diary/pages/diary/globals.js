import {renderFacts, previewCard, flushEdits} from './people.js';
const $ = id => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const node = (tag, text = '') => { const el = document.createElement(tag); el.textContent = text; return el; };
let dynamicData, promptDefaults, peopleOffset = 0, peopleVersion = 0, dynamicVersion = 0;
let dynamicDirty = false, promptsDirty = false, currentView = 'diary';
let diaryNotice = '';
let requestedPeopleBot='', activePeopleUid='', activePeopleBot='', peopleDirectory=[], peopleSearchTimer;
const dynamicChanges = new Set();
function dynamicChange(key) { dynamicChanges.add(key); dynamicDirty = true; }
function dynamicSaved(key) { dynamicChanges.delete(key); dynamicDirty = dynamicChanges.size > 0; }
const busyViews = new Set();
async function perform(fn, button) {
  if (busyViews.has(currentView) || !(await flushEdits())) return;
  const view = currentView;
  busyViews.add(view);
  const controls = [...$(`${view}-view`).querySelectorAll('button,input,select,textarea')];
  const states = controls.map(el => el.disabled);
  controls.forEach(el => { el.disabled = true; });
  try { await window.DiaryUI.run(async () => { await bridge.ready(); return fn(); }, button); }
  finally {
    controls.forEach((el,i) => { if (el.isConnected) el.disabled = states[i]; });
    for (const el of $(`${view}-view`).querySelectorAll('[data-locked]')) el.disabled = el.dataset.locked === 'true';
    busyViews.delete(view);
  }
}
function accounts(select, rows, active) {
  select.replaceChildren();
  for (const account of rows) { const opt = node('option', `机器人 ${account.bot}`); opt.value = account.bot; select.append(opt); }
  if (active) select.value = active;
}
async function loadDynamic() {
  const version = ++dynamicVersion;
  const params = {};
  if ($('dynamic-account').value) params.bot = $('dynamic-account').value;
  if ($('dynamic-day').value) params.day = $('dynamic-day').value;
  const data = await bridge.apiGet('global', params);
  if (version !== dynamicVersion) return;
  dynamicData = data;
  accounts($('dynamic-account'), data.accounts, data.bot);
  $('dynamic-day').value = data.day;
  const settings = data.accounts.find(a => a.bot === data.bot)?.settings;
  const provider=$('dynamic-settings').elements.namedItem('provider_id');
  provider.replaceChildren();
  const follow=node('option',data.default_provider_id ? `跟随插件动态模型 · ${data.default_provider_id}` : '跟随所选参考会话模型'); follow.value=''; provider.append(follow);
  for (const item of data.providers || []) { const option=node('option',`${item.id}${item.model ? ' · '+item.model : ''}`); option.value=item.id; provider.append(option); }
  if (settings?.provider_id && ![...provider.options].some(option => option.value===settings.provider_id)) { const option=node('option',`${settings.provider_id}（当前未加载，原设置保留）`); option.value=settings.provider_id; provider.append(option); }
  const context = $('dynamic-settings').elements.namedItem('context_session'); context.replaceChildren();
  const auto = node('option', '自动选择配置参考会话'); auto.value = ''; context.append(auto);
  for (const session of data.sessions) { const option = node('option', `${session.name} · ${session.target}`); option.value = session.id; context.append(option); }
  if (settings) for (const [key,value] of Object.entries(settings)) {
    const input = $('dynamic-settings').elements.namedItem(key); if (!input) continue;
    if (input.type === 'checkbox') input.checked = value; else input.value = value;
  }
  $('dynamic-legacy').hidden = !data.legacy.length;
  $('dynamic-sessions').replaceChildren();
  for (const session of data.sessions) {
    const label = node('label'); label.className = 'switch'; const input = node('input'); input.type = 'checkbox'; input.dataset.sid = session.id; input.checked = session.settings.include_in_dynamic !== false;
    label.append(input, node('span', `${session.kind === 'group' ? '群聊' : '私聊'} · ${session.settings.label || session.name} · ${session.target}`)); $('dynamic-sessions').append(label);
  }
  const post = data.post;
  for (const id of ['dynamic-generate','dynamic-save','dynamic-publish','dynamic-draft']) {
    $(id).dataset.locked = String(post?.state === 'sending');
    if (id==='dynamic-publish' && ['done','unknown'].includes(post?.state)) $(id).dataset.locked='true';
    $(id).disabled = $(id).dataset.locked === 'true';
  }
  $('dynamic-draft').value = post?.draft || '';
  const labels = {draft:'草稿',done:'已发布，可重新生成',sending:'发送中，请先核实',unknown:'结果待核实，不自动重发',error:'任务失败',empty:'无当日材料'};
  $('dynamic-state').textContent = post ? labels[post.state] || post.state : '尚未生成';
  const uncertain=['sending','unknown'].includes(data.last_delivery?.state);
  $('dynamic-result').textContent = uncertain ? '上次发送结果待核实，自动发布已暂停。请先核实 QQ 空间；再次手动发布成功后恢复自动计划。' : post?.error || '同一天可多次生成综合草稿；生成草稿不会写入或修改任何会话日记。';
  $('dynamic-generate').textContent=post?.draft ? '重新生成综合草稿' : '生成综合草稿';
  $('dynamic-publish').textContent=post?.state==='done' ? '已发布，先重新生成草稿' : post?.state==='unknown' ? '请核实后重新生成草稿' : '发布到 QQ 空间';
  $('dynamic-deliveries').replaceChildren();
  for (const item of data.deliveries || []) $('dynamic-deliveries').append(node('p',`${new Date(item.updated).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})} · ${({done:'发布成功',preparing:'生成中',sending:'发送中',unknown:'结果待核实',error:'生成失败',empty:'无材料，已跳过'})[item.state] || item.state}${item.slot ? ' · 自动' : ' · 手动'}`));
  if (!data.deliveries?.length) $('dynamic-deliveries').append(node('p','暂无最近发布记录。'));
  $('dynamic-provenance').replaceChildren();
  for (const source of JSON.parse(post?.sources || '[]')) $('dynamic-provenance').append(node('p', `${source.day} · ${source.name}`));
  dynamicDirty = false;
  dynamicChanges.clear();
}
async function confirmDiscard(dirty) {
  return !dirty || window.DiaryUI.askConfirmation('放弃未保存修改？', '当前内容尚未保存，切换或刷新将放弃修改。', '放弃修改');
}
for (const button of document.querySelectorAll('[data-view]')) button.onclick = async () => {
  if (busyViews.size || !(await flushEdits())) return;
  if (!(await confirmDiscard(currentView === 'dynamic' ? dynamicDirty : currentView === 'prompts' ? promptsDirty : false))) return;
  if (currentView === 'diary') diaryNotice = $('notice').textContent;
  currentView = button.dataset.view;
  $('notice').textContent = currentView === 'diary' ? diaryNotice : {dynamic:'每日动态 · 按机器人账号汇总当天所有参与会话',people:'人物记忆 · 按明确 QQ UID 跨会话管理',prompts:'提示词 · 独立编辑三类任务的写作与提取要求'}[currentView];
  $('notice').title = $('notice').textContent; $('notice').classList.remove('error');
  for (const view of ['diary','dynamic','people','prompts']) $(`${view}-view`).hidden = view !== currentView;
  if (currentView === 'diary') window.dispatchEvent(new Event('person-memory-changed'));
  document.querySelectorAll('[data-view]').forEach(el => { el.classList.toggle('active', el === button); el.setAttribute('aria-pressed', String(el === button)); });
  if (currentView !== 'diary') await perform(() => currentView === 'dynamic' ? loadDynamic() : currentView === 'people' ? loadPeople(true) : loadPrompts(), button);
};
$('dynamic-settings').addEventListener('input', () => dynamicChange('settings'));
$('dynamic-draft').oninput = () => dynamicChange('draft');
$('dynamic-sessions').addEventListener('input', () => dynamicChange('sources'));
for (const id of ['dynamic-load','dynamic-refresh']) $(id).onclick = () => perform(async () => { if (await confirmDiscard(dynamicDirty)) await loadDynamic(); }, $(id));
$('dynamic-account').onchange = () => perform(async () => { if (await confirmDiscard(dynamicDirty)) await loadDynamic(); else $('dynamic-account').value = dynamicData.bot; }, $('dynamic-load'));
$('dynamic-day').onchange = () => perform(async () => { if (await confirmDiscard(dynamicDirty)) await loadDynamic(); else $('dynamic-day').value = dynamicData.day; }, $('dynamic-load'));
$('dynamic-settings').onsubmit = event => { event.preventDefault(); perform(async () => {
  const settings = {};
  for (const input of $('dynamic-settings').elements) if (input.name) settings[input.name] = input.type === 'checkbox' ? input.checked : ['publish_every','qzone_right'].includes(input.name) ? Number(input.value) : input.value;
  await bridge.apiPost('global/action', {action:'settings', bot:dynamicData.bot, settings});
  dynamicSaved('settings'); window.DiaryUI.toast('success','账号发布设置已保存');
}, $('dynamic-settings').querySelector('button')); };
$('dynamic-save-sources').onclick = () => perform(async () => {
  for (const input of $('dynamic-sessions').querySelectorAll('input')) await bridge.apiPost('settings', {sid:input.dataset.sid,settings:{include_in_dynamic:input.checked}});
  dynamicSaved('sources'); window.DiaryUI.toast('success','参与范围已保存');
}, $('dynamic-save-sources'));
$('dynamic-generate').onclick = () => perform(async () => {
  if (!(await confirmDiscard(dynamicDirty))) return;
  await bridge.apiPost('global/action', {action:'draft',bot:dynamicData.bot,day:$('dynamic-day').value});
  await loadDynamic(); window.DiaryUI.toast(dynamicData.post?.state === 'empty' ? 'info' : 'success', dynamicData.post?.state === 'empty' ? '当日无可用材料' : '综合草稿已生成', $('dynamic-result').textContent);
}, $('dynamic-generate'));
$('dynamic-save').onclick = () => perform(async () => {
  await bridge.apiPost('global/action', {action:'save_draft',bot:dynamicData.bot,day:$('dynamic-day').value,text:$('dynamic-draft').value});
  dynamicSaved('draft'); window.DiaryUI.toast('success','动态草稿已保存');
}, $('dynamic-save'));
$('dynamic-publish').onclick = () => perform(async () => {
  if (dynamicDirty) throw new Error('请先保存设置或草稿，再发布。');
  const uncertain=['sending','unknown'].includes(dynamicData.last_delivery?.state) || dynamicData.post?.state==='unknown';
  if (!(await window.DiaryUI.askConfirmation('发布每日综合动态？', `账号 ${dynamicData.bot} · ${$('dynamic-day').value}\n将当前综合草稿发布到 QQ 空间。${uncertain ? '\n上次发送结果不明确，请先核实空间；本次确认会再次发布。' : ''}`, '确认发布'))) return false;
  const result = await bridge.apiPost('global/action',{action:'publish',confirmed:true,bot:dynamicData.bot,day:$('dynamic-day').value});
  await loadDynamic(); window.DiaryUI.toast(dynamicData.post?.state === 'done' ? 'success' : 'info','动态任务完成', result.message);
}, $('dynamic-publish'));
function renderPeopleOptions() {
  $('people-options').replaceChildren();
  for (const person of peopleDirectory) {
    const card=previewCard(person, () => perform(async () => {
      activePeopleUid=person.uid; $('people-picker').open=false; renderPeopleOptions(); await loadPeopleFacts(true);
    },$('people-refresh')));
    card.setAttribute('aria-pressed',String(person.uid===activePeopleUid));
    $('people-options').append(card);
  }
  if (!peopleDirectory.length) $('people-options').append(node('p','暂无匹配人物，可尝试搜索其他 UID。'));
}
async function loadPeople(reset) {
  const version=++peopleVersion;
  const params={q:$('people-search').value};
  if (requestedPeopleBot || $('people-account').value) params.bot=requestedPeopleBot || $('people-account').value;
  requestedPeopleBot='';
  const data=await bridge.apiGet('people',params);
  if (version!==peopleVersion) return;
  if (activePeopleBot!==data.bot) { activePeopleUid=''; activePeopleBot=data.bot; }
  accounts($('people-account'),data.accounts,data.bot); peopleDirectory=data.people;
  if (!activePeopleUid) activePeopleUid=peopleDirectory[0]?.uid || '';
  renderPeopleOptions(); await loadPeopleFacts(reset);
}
async function loadPeopleFacts(reset=true) {
  if (reset) { peopleOffset=0; $('people-list').replaceChildren(); }
  const person=peopleDirectory.find(p => p.uid===activePeopleUid);
  $('people-current').textContent=activePeopleUid ? `${person?.name || '用户'} · UID ${activePeopleUid}` : '选择人物 UID';
  $('people-title').textContent=activePeopleUid ? `${person?.name || '用户'}的记忆 · UID ${activePeopleUid}` : '选择一个人物';
  $('people-forget').dataset.locked=String(!activePeopleUid);
  $('people-forget').disabled=!activePeopleUid;
  if (!activePeopleUid) { $('people-list').append(node('p','暂无人物记忆，收到聊天后会逐步积累。')); $('people-more').hidden=true; $('people-count').textContent=''; return; }
  const bot=activePeopleBot, uid=activePeopleUid;
  const data=await bridge.apiGet('profiles',{bot,uid,offset:peopleOffset});
  if (bot!==activePeopleBot || uid!==activePeopleUid) return;
  renderFacts($('people-list'),data.facts,bot,{append:!reset,onDelete:() => { peopleOffset=Math.max(0,peopleOffset-1); $('people-count').textContent=`已显示 ${peopleOffset} 条 · 自动保存`; }});
  peopleOffset+=data.facts.length; $('people-count').textContent=`已显示 ${peopleOffset} 条 · 自动保存`;
  $('people-more').hidden=data.facts.length<100;
}
for (const id of ['people-refresh']) $(id).onclick=() => perform(() => loadPeople(true),$(id));
$('people-account').onchange=async () => {
  if (!(await flushEdits())) { $('people-account').value=activePeopleBot; return; }
  await perform(async () => { activePeopleUid=''; await loadPeople(true); },$('people-refresh'));
};
$('people-search').oninput=() => {
  clearTimeout(peopleSearchTimer);
  peopleSearchTimer=setTimeout(async () => {
    const version=++peopleVersion;
    await window.DiaryUI.run(async () => {
      const data=await bridge.apiGet('people',{bot:activePeopleBot,q:$('people-search').value});
      if (version===peopleVersion) { peopleDirectory=data.people; renderPeopleOptions(); }
    });
  },250);
};
$('people-more').onclick=() => perform(() => loadPeopleFacts(false),$('people-more'));
$('people-forget').onclick=() => perform(async () => {
  const uid=activePeopleUid; if (!uid) return;
  if (!(await window.DiaryUI.askConfirmation('忘记这个人的历史记忆？',`UID ${uid} 的所有会话画像将删除；旧消息不会用于重建，日记原文保留。`,'忘记该人物',true))) return false;
  await bridge.apiPost('profiles/action',{action:'forget',bot:activePeopleBot,uid,confirmed:true});
  activePeopleUid=''; window.dispatchEvent(new Event('person-memory-changed'));
  await loadPeople(true); window.DiaryUI.toast('success','已忘记该人物历史记忆');
},$('people-forget'));
document.addEventListener('click',event => { if (!$('people-picker').contains(event.target)) $('people-picker').open=false; });
async function loadPrompts() {
  const data = await bridge.apiGet('prompts'); promptDefaults = data.defaults;
  for (const [key,value] of Object.entries(data.values)) $('prompts-form').elements.namedItem(key).value = value;
  promptsDirty = false;
}
$('prompts-form').oninput = () => { promptsDirty = true; };
$('prompts-refresh').onclick = () => perform(async () => { if (await confirmDiscard(promptsDirty)) await loadPrompts(); }, $('prompts-refresh'));
async function savePrompts(values) {
  const saved = await bridge.apiPost('prompts', values);
  for (const [key,value] of Object.entries(saved)) $('prompts-form').elements.namedItem(key).value = value;
  promptsDirty = false; window.DiaryUI.toast('success','三组提示词已保存');
}
$('prompts-form').onsubmit = event => { event.preventDefault(); perform(() => {
  const values = {}; for (const input of $('prompts-form').elements) if (input.name) values[input.name] = input.value;
  return savePrompts(values);
}, $('prompts-form').querySelector('button')); };
$('prompts-reset').onclick = () => perform(async () => {
  if (await window.DiaryUI.askConfirmation('恢复默认提示词？','三组自定义提示词会替换为默认内容并保存。','恢复默认')) await savePrompts(promptDefaults);
}, $('prompts-reset'));
const refreshDiary = $('refresh').onclick;
$('refresh').onclick = () => currentView === 'diary' ? refreshDiary() : perform(async () => {
  if (!(await confirmDiscard(currentView === 'dynamic' ? dynamicDirty : currentView === 'prompts' ? promptsDirty : false))) return;
  if (currentView === 'dynamic') await loadDynamic();
  if (currentView === 'people') await loadPeople(true);
  if (currentView === 'prompts') await loadPrompts();
}, $('refresh'));
