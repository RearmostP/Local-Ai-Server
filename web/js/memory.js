/* זיכרון אוטומטי (וקטורי) לכל אג'נט: חלון הגדרות נפרד.
   מתג כללי + מתג לאג'נט הנבחר, רשימת הזכרונות השמורים עם
   תאריך ומקור, עריכה במקום, מחיקה עם אישור והוספה ידנית.
   לא להתבלבל עם /api/memory — זה מוניטור החומרה. כאן
   /api/agent-memory/*. אחרי כל שינוי טוענים מחדש מהשרת,
   הוא מקור האמת, בלי לנחש צורת תשובה של POST. */

let memoryAgentId = null;
let memoryData = null;
let memoryEditingId = null;
let memoryDeleting = null;
let memoryLoadSeq = 0;

async function openMemoryView() {
  openSettingsView('memory', 'זיכרון');
  /* רשימת האג'נטים עוד לא הגיעה (כניסה ראשונה להגדרות):
     מחכים לריענון שכבר רץ במקום להציג בורר ריק. */
  if (!AppState.agents.length) await refreshSettings();
  renderMemoryAgentOptions();
  loadAgentMemory();
}

/* בורר האג'נט: אותה רשימה ואותו מצב כמו שאר הממשק.
   ברירת מחדל האג'נט הפעיל בשיחה, בלי לשנות אותו —
   צפייה בזיכרון של אג'נט אחר לא מחליפה שיחה. */
function renderMemoryAgentOptions() {
  const select = document.getElementById('memoryAgentSelect');
  if (!select) return;
  const valid = id => AppState.agents.some(a => a.id === id);
  if (!valid(memoryAgentId)) {
    memoryAgentId = valid(AppState.agent) ? AppState.agent
      : (AppState.agents[0] && AppState.agents[0].id) || null;
  }
  select.innerHTML = '';
  AppState.agents.forEach(a => {
    const option = document.createElement('option');
    option.value = a.id;
    option.textContent = a.name + ' (' + a.id + ')';
    select.appendChild(option);
  });
  if (memoryAgentId) select.value = memoryAgentId;
  select.disabled = !AppState.agents.length;
}

function selectMemoryAgent(agentId) {
  memoryAgentId = agentId;
  memoryEditingId = null;
  loadAgentMemory();
}

async function loadAgentMemory() {
  const seq = ++memoryLoadSeq;
  renderMemoryAgentOptions();
  if (!memoryAgentId) {
    memoryData = null;
    renderAgentMemory();
    return;
  }
  const box = document.getElementById('memoryList');
  if (box) box.innerHTML =
    '<div class="memory-empty">טוען זכרונות…</div>';
  try {
    const data = await apiGet('/api/agent-memory/list?agent=' +
      encodeURIComponent(memoryAgentId), {timeoutMs: 15000});
    if (seq !== memoryLoadSeq) return;
    if (data.error) throw new Error(data.error);
    memoryData = data;
    renderAgentMemory();
  } catch (e) {
    if (seq !== memoryLoadSeq) return;
    memoryData = null;
    renderMemoryError();
  }
}

function setMemorySwitch(id, on, disabled) {
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.toggle('on', !!on);
  el.setAttribute('aria-checked', on ? 'true' : 'false');
  el.disabled = !!disabled;
}

function renderAgentMemory() {
  const data = memoryData;
  const box = document.getElementById('memoryList');
  const count = document.getElementById('memoryCount');
  const note = document.getElementById('memoryUnavailable');
  const hint = document.getElementById('memoryAutoHint');
  const addBtn = document.getElementById('memoryAddBtn');
  const addInput = document.getElementById('memoryAddInput');
  if (!box) return;
  if (!data) {
    /* אין אג'נטים בכלל */
    setMemorySwitch('memoryGlobalToggle', false, true);
    setMemorySwitch('memoryAgentToggle', false, true);
    note.classList.add('hidden');
    hint.classList.add('hidden');
    count.textContent = '';
    box.innerHTML =
      '<div class="memory-empty">אין אג׳נטים זמינים</div>';
    addBtn.disabled = true;
    addInput.disabled = true;
    return;
  }
  const enabled = data.enabled !== false;
  /* Qdrant לא זמין: הערה ברורה, המתגים עדיין עובדים
     ונשמרים; הוספה/עריכה/מחיקה מושבתות עד שהוא חוזר. */
  note.classList.toggle('hidden', enabled);
  setMemorySwitch('memoryGlobalToggle', data.global_auto, false);
  setMemorySwitch('memoryAgentToggle', data.auto, false);
  const agent = AppState.agents.find(a => a.id === memoryAgentId);
  document.getElementById('memoryAgentToggleSub').textContent =
    'שמירה אוטומטית עבור ' +
    (agent ? agent.name : (data.agent || memoryAgentId));
  /* מתג אג'נט דלוק אבל הכללי כבוי: בפועל לא נשמר כלום */
  const blockedByGlobal = !data.global_auto && data.auto;
  hint.classList.toggle('hidden', !blockedByGlobal);
  if (blockedByGlobal) {
    hint.textContent = 'המתג הכללי כבוי, אז בפועל לא יישמר ' +
      'זיכרון אוטומטי עד שהוא יודלק.';
  }
  addBtn.disabled = !enabled;
  addInput.disabled = !enabled;
  const memories = Array.isArray(data.memories) ? data.memories : [];
  count.textContent = memories.length ? String(memories.length) : '';
  box.innerHTML = '';
  if (!memories.length) {
    const empty = document.createElement('div');
    empty.className = 'memory-empty';
    empty.textContent = enabled
      ? 'אין עדיין זכרונות שמורים לאג׳נט הזה. ' +
        'זכרונות אוטומטיים יופיעו כאן, או אפשר להוסיף אחד ידנית למטה.'
      : 'אין זכרונות שמורים להצגה כרגע.';
    box.appendChild(empty);
    return;
  }
  memories.forEach(m => box.appendChild(memoryItem(m, enabled)));
  const editing = box.querySelector('.memory-edit-input');
  if (editing) editing.focus();
}

function renderMemoryError() {
  const box = document.getElementById('memoryList');
  document.getElementById('memoryUnavailable').classList.add('hidden');
  document.getElementById('memoryAutoHint').classList.add('hidden');
  document.getElementById('memoryCount').textContent = '';
  setMemorySwitch('memoryGlobalToggle', false, true);
  setMemorySwitch('memoryAgentToggle', false, true);
  document.getElementById('memoryAddBtn').disabled = true;
  document.getElementById('memoryAddInput').disabled = true;
  box.innerHTML = '';
  const empty = document.createElement('div');
  empty.className = 'memory-empty';
  empty.textContent = 'טעינת הזיכרון נכשלה';
  const retry = document.createElement('button');
  retry.type = 'button';
  retry.className = 'memory-action-btn';
  retry.textContent = 'נסה שוב';
  retry.onclick = () => loadAgentMemory();
  empty.appendChild(document.createElement('br'));
  empty.appendChild(retry);
  box.appendChild(empty);
}

function memorySourceText(source) {
  const labels = {
    auto: 'אוטומטי',
    automatic: 'אוטומטי',
    manual: 'ידני',
    chat: 'משיחה',
    session: 'משיחה',
  };
  if (!source) return '';
  return labels[String(source).toLowerCase()] || String(source);
}

function formatMemoryDate(value) {
  if (value == null || value === '') return '';
  let date;
  if (typeof value === 'number') {
    /* שניות או מילישניות מאז epoch, לפי גודל */
    date = new Date(value < 1e12 ? value * 1000 : value);
  } else {
    date = new Date(value);
  }
  if (isNaN(date)) return String(value);
  return date.toLocaleDateString('he-IL', {
    day: '2-digit', month: '2-digit', year: 'numeric',
  }) + ' ' + date.toLocaleTimeString('he-IL', {
    hour: '2-digit', minute: '2-digit',
  });
}

function memoryItem(memory, enabled) {
  const item = document.createElement('div');
  item.className = 'memory-item';
  if (memoryEditingId === memory.id) {
    const input = document.createElement('textarea');
    input.className = 'memory-edit-input';
    input.rows = 3;
    input.value = memory.text || '';
    const actions = document.createElement('div');
    actions.className = 'memory-actions';
    const save = document.createElement('button');
    save.type = 'button';
    save.className = 'memory-action-btn primary';
    save.textContent = 'שמור';
    save.onclick = () => saveEditMemory(memory.id, input, save);
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'memory-action-btn';
    cancel.textContent = 'ביטול';
    cancel.onclick = () => {
      memoryEditingId = null;
      renderAgentMemory();
    };
    actions.append(save, cancel);
    item.append(input, actions);
    return item;
  }
  const text = document.createElement('div');
  text.className = 'memory-text';
  text.textContent = memory.text || '';
  const meta = document.createElement('div');
  meta.className = 'memory-meta';
  meta.textContent = [formatMemoryDate(memory.date),
    memorySourceText(memory.source)].filter(Boolean).join(' · ');
  if (memory.source_session) {
    meta.title = 'שיחת מקור: ' + memory.source_session;
  }
  const actions = document.createElement('div');
  actions.className = 'memory-actions';
  const edit = document.createElement('button');
  edit.type = 'button';
  edit.className = 'memory-action-btn';
  edit.textContent = 'עריכה';
  edit.disabled = !enabled;
  edit.onclick = () => {
    memoryEditingId = memory.id;
    renderAgentMemory();
  };
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.className = 'memory-action-btn danger';
  remove.textContent = 'מחיקה';
  remove.disabled = !enabled;
  remove.onclick = () => openDeleteMemory(memory);
  actions.append(edit, remove);
  item.append(text, meta, actions);
  return item;
}

/* מתג כללי בלי שדה agent, מתג אג'נט עם agent — זו ההבחנה ב-API */
async function toggleMemoryAuto(scope) {
  if (!memoryData) return;
  const on = scope === 'global'
    ? !memoryData.global_auto : !memoryData.auto;
  const body = scope === 'global'
    ? {auto: on} : {agent: memoryAgentId, auto: on};
  setMemorySwitch('memoryGlobalToggle',
    memoryData.global_auto, true);
  setMemorySwitch('memoryAgentToggle', memoryData.auto, true);
  try {
    const data = await apiPost('/api/agent-memory/toggle', body);
    if (data.error) throw new Error(data.error);
  } catch (e) {
    showToast('שינוי המתג נכשל');
  }
  /* בכל מקרה מסנכרנים מהשרת: הצלחה מראה את המצב האמיתי,
     כשל מחזיר את המתג למצב שהיה. */
  loadAgentMemory();
}

async function addAgentMemory() {
  const input = document.getElementById('memoryAddInput');
  const text = input.value.trim();
  if (!text || !memoryAgentId) {
    showToast('צריך טקסט לזיכרון');
    return;
  }
  const btn = document.getElementById('memoryAddBtn');
  btn.disabled = true;
  try {
    const data = await apiPost('/api/agent-memory/add',
      {agent: memoryAgentId, text});
    if (data.error) {
      showToast('ההוספה נכשלה: ' + data.error);
      return;
    }
    input.value = '';
    showToast('הזיכרון נוסף');
    loadAgentMemory();
  } catch (e) {
    showToast('ההוספה נכשלה, החיבור לשרת נכשל');
  } finally {
    btn.disabled = !memoryData || memoryData.enabled === false;
  }
}

async function saveEditMemory(id, input, btn) {
  const text = input.value.trim();
  if (!text) { showToast('צריך טקסט לזיכרון'); return; }
  btn.disabled = true;
  try {
    const data = await apiPost('/api/agent-memory/update',
      {agent: memoryAgentId, id, text});
    if (data.error) {
      showToast('העריכה נכשלה: ' + data.error);
      return;
    }
    memoryEditingId = null;
    showToast('הזיכרון עודכן');
    loadAgentMemory();
  } catch (e) {
    showToast('העריכה נכשלה, החיבור לשרת נכשל');
  } finally {
    btn.disabled = false;
  }
}

function openDeleteMemory(memory) {
  memoryDeleting = memory;
  document.getElementById('memoryDeleteText').textContent =
    memory.text || '';
  document.getElementById('memoryDeleteBackdrop')
    .classList.remove('hidden');
  document.getElementById('memoryDeleteSheet')
    .classList.remove('hidden');
}

function closeDeleteMemory() {
  memoryDeleting = null;
  document.getElementById('memoryDeleteBackdrop')
    .classList.add('hidden');
  document.getElementById('memoryDeleteSheet')
    .classList.add('hidden');
}

async function confirmDeleteMemory() {
  if (!memoryDeleting) return;
  const id = memoryDeleting.id;
  closeDeleteMemory();
  try {
    const data = await apiPost('/api/agent-memory/delete',
      {agent: memoryAgentId, id});
    if (data.error) {
      showToast('המחיקה נכשלה: ' + data.error);
      return;
    }
    if (memoryEditingId === id) memoryEditingId = null;
    showToast('הזיכרון נמחק');
    loadAgentMemory();
  } catch (e) {
    showToast('המחיקה נכשלה, החיבור לשרת נכשל');
  }
}
