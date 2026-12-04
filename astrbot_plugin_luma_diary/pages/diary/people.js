const $ = id => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const node = (tag,text='') => { const el=document.createElement(tag); el.textContent=text; return el; };
const editors = new Set();
let modalPerson=null, modalOffset=0, modalVersion=0, modalBusy=false, toastParent;
window.addEventListener('beforeunload', event => {
  if ([...editors].some(state => state.input.isConnected && state.input.value.trim()!==state.saved)) { event.preventDefault(); event.returnValue=''; }
});

function changed() { window.dispatchEvent(new Event('person-memory-changed')); }
function memoryText(fact) {
  const text=fact.fact || fact.preview || '';
  return ['legacy','diary'].includes(fact.origin) ? text.split('\n').map(line => line.replace(/[ \t]*[，；。;（(]?[ \t]*(?:原话依据|依据|证据|来源)[ \t]*[：:].*$/, '').trim()).filter(Boolean).join('\n') : text;
}
async function save(state) {
  clearTimeout(state.timer);
  if (state.pending) return state.pending;
  state.pending=(async () => {
    while (state.input.isConnected && state.input.value.trim() !== state.saved) {
      const value=state.input.value.trim();
      if (!value) { state.status.textContent='内容为空，请继续输入或删除这条记忆。'; state.status.className='autosave-status error'; return false; }
      state.status.textContent='正在自动保存…'; state.status.className='autosave-status'; state.input.setAttribute('aria-busy','true');
      try {
        const result=await bridge.apiPost('profiles/action',{action:'edit',bot:state.bot,id:state.fact.id,text:value});
        if (!result.fact?.id) throw new Error('保存结果不完整，请重载插件并刷新页面。');
        Object.assign(state.fact,result.fact); state.saved=value; changed();
        state.status.textContent='✓ 已自动保存'; state.status.className='autosave-status saved'; state.retry.hidden=true;
      } catch(error) {
        state.status.textContent=`保存失败：${error.message}。修改仍保留在输入框内。`; state.status.className='autosave-status error'; state.retry.hidden=false; return false;
      } finally { state.input.removeAttribute('aria-busy'); }
    }
    return true;
  })();
  try { return await state.pending; } finally { state.pending=null; }
}
export async function flushEdits(root=null) {
  for (const state of editors) {
    if (!state.input.isConnected) { clearTimeout(state.timer); editors.delete(state); continue; }
    if (root && !root.contains(state.input)) continue;
    if (!(await save(state))) { state.input.focus(); return false; }
  }
  return true;
}
export function previewCard(person, onOpen) {
  const card=node('button'); card.type='button'; card.className='person-preview';
  const avatar=node('span',(person.name || person.uid).slice(0,1)); avatar.className='person-avatar'; avatar.setAttribute('aria-hidden','true');
  const content=node('span'); content.className='person-preview-content';
  content.append(node('strong',person.name || `用户 ${person.uid}`),node('small',`UID ${person.uid}`),node('p',memoryText(person) || person.facts?.slice(0,2).map(memoryText).join('；') || '暂无当前记忆，点击查看'));
  card.append(avatar,content,node('span','›')); card.onclick=onOpen; return card;
}
export function renderFacts(container,facts,bot,{append=false,onDelete=null}={}) {
  if (!append) container.replaceChildren();
  for (const fact of facts) {
    const card=node('section'); card.className='person-fact'; card.dataset.factId=fact.id;
    const head=node('div'); head.className='section-head'; head.append(node('h3',fact.topic || '记忆'),node('small',fact.day));
    const input=node('textarea'); input.rows=3; input.maxLength=1000; input.value=memoryText(fact); input.setAttribute('aria-label',`编辑 UID ${fact.uid} 的记忆`);
    const status=node('span','编辑后自动保存'); status.className='autosave-status'; status.setAttribute('role','status');
    const retry=node('button','重试保存'); retry.type='button'; retry.hidden=true;
    const remove=node('button','删除这条记忆'); remove.type='button'; remove.className='danger';
    const actions=node('div'); actions.className='memory-edit-actions'; actions.append(status,retry,remove);
    const state={input,status,retry,fact:{...fact},bot,saved:input.value.trim(),pending:null,timer:null}; editors.add(state);
    input.oninput=() => { clearTimeout(state.timer); status.textContent='修改待自动保存…'; status.className='autosave-status'; retry.hidden=true; state.timer=setTimeout(() => save(state),700); };
    input.onblur=() => save(state);
    retry.onclick=() => save(state);
    remove.onclick=async () => {
      clearTimeout(state.timer);
      if (state.pending) await state.pending;
      if (!(await window.DiaryUI.askConfirmation('删除这条记忆？','删除当前人物的这一条记忆，不删除日记原文。','删除',true))) return;
      await window.DiaryUI.run(async () => {
        await bridge.apiPost('profiles/action',{action:'delete',bot,id:state.fact.id});
        editors.delete(state); clearTimeout(state.timer); card.remove(); changed();
        if (onDelete) await onDelete();
      },remove,'删除中…');
    };
    card.append(head,input,actions); container.append(card);
  }
  if (!append && !facts.length) container.append(node('p','此人物暂无当前记忆。'));
}
async function modalFacts(append=false) {
  const version=++modalVersion;
  const target={...modalPerson};
  const data=await bridge.apiGet('profiles',{bot:target.bot,uid:target.uid,offset:append?modalOffset:0});
  if (version!==modalVersion || !$('person-dialog').open) return;
  if (!append) modalOffset=0;
  renderFacts($('person-content'),data.facts,target.bot,{append}); modalOffset+=data.facts.length;
  $('person-more').hidden=data.facts.length<100;
}
export async function openPerson(person) {
  if (modalBusy || $('person-dialog').open) return;
  if (!(await flushEdits())) return;
  modalPerson=person; modalOffset=0;
  $('person-title').textContent=`${person.name || '人物'} · UID ${person.uid}`;
  $('person-description').textContent='跨会话的当前人物记忆。编辑后稍停或离开输入框会自动保存。';
  $('person-content').textContent='正在读取人物记忆…'; $('person-more').hidden=true;
  $('person-dialog').showModal(); document.body.classList.add('person-open'); toastParent=$('toasts').parentElement; $('person-dialog').append($('toasts'));
  await window.DiaryUI.run(() => modalFacts());
}
async function closePerson() {
  if (modalBusy) return; modalBusy=true;
  try {
    if (!(await flushEdits($('person-dialog')))) {
      if (!(await window.DiaryUI.askConfirmation('有修改尚未保存','保存未完成，关闭将放弃输入框中的未保存修改。','放弃并关闭',true))) return;
      for (const state of editors) if ($('person-dialog').contains(state.input)) { clearTimeout(state.timer); editors.delete(state); }
    }
    $('person-dialog').close();
  } finally { modalBusy=false; }
}
$('person-close').onclick=closePerson;
$('person-dialog').addEventListener('cancel',event => { event.preventDefault(); closePerson(); });
$('person-dialog').addEventListener('close',() => { modalVersion++; document.body.classList.remove('person-open'); (toastParent?.isConnected ? toastParent : document.body).append($('toasts')); $('person-content').replaceChildren(); });
$('person-more').onclick=() => window.DiaryUI.run(async () => { if (await flushEdits()) await modalFacts(true); },$('person-more'),'读取中…');
