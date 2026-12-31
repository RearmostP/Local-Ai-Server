/* ניהול אג'נטים: בחירה בשיחה, חלון יצירה וחלון עריכה.
   שני חלונות נפרדים בהגדרות כדי שלא יהיה עומס: יצירה
   (שם, מזהה, תבנית/אישיות, הרשאות) ועריכה (אישיות, זיכרון,
   הרשאות, שינוי שם, מחיקה). בחירת אג'נט גם מהשיחה עצמה,
   בכפתור למעלה; מעבר אג'נט = שיחה חדשה וניקוי זיכרון מודל. */

function agentPermissionsText(a) {
  const parts = [];
  parts.push(a.tool_profile === 'readonly'
    ? 'קריאה בלבד' : 'כל הכלים');
  if (a.read_scope === 'system') parts.push('קריאה בכל המערכת');
  parts.push(a.root_capable ? 'Root אפשרי' : 'בלי Root');
  if (a.temperature != null) parts.push('Temperature ' + a.temperature);
  if (a.default) parts.push('ברירת מחדל');
  return parts.join(' · ');
}

/* רשימת האג'נטים מהשרת: בורר בשיחה + רשימה בהגדרות.
   נקרא בכל ריענון הגדרות, לכן לא נוגע בטפסי יצירה/עריכה
   פתוחים חוץ מאפשרויות בחירת האג'נט לעריכה. */
function renderAgents(list) {
  AppState.agents = (list || []).filter(a => !a.root);
  /* האג'נט הפעיל נמחק (מהחלון הזה או ממקום אחר): עוברים
     לראשון שנשאר, עם שיחה חדשה, במקום להישאר על אג'נט מת. */
  if (AppState.agent && AppState.agents.length &&
      !AppState.agents.some(a => a.id === AppState.agent)) {
    const first = AppState.agents[0];
    AppState.agent = first.id;
    AppState.agentName = first.name;
    AppState.session = 'web-' + Date.now();
    clearAttachment();
    document.getElementById('messagesContainer').innerHTML =
      '<div class="empty-chat">שיחה חדשה מוכנה.</div>';
    resetModelContext('agent');
    loadHistory();
  }
  const active = AppState.agents.find(a => a.id === AppState.agent);
  if (active) AppState.agentName = active.name;
  renderAgentPicker();
  renderAgentSettingsList();
  renderEditAgentOptions();
}

function renderAgentPicker() {
  const label = document.getElementById('agentPickerName');
  if (label) label.textContent = AppState.agentName || 'אג׳נט';
  const box = document.getElementById('agentPickerList');
  if (!box) return;
  box.innerHTML = '';
  AppState.agents.forEach(a => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'agent-picker-item' +
      (a.id === AppState.agent ? ' active' : '');
    const name = document.createElement('span');
    name.className = 'agent-picker-item-name';
    name.textContent = a.name;
    const sub = document.createElement('span');
    sub.className = 'agent-picker-item-sub';
    sub.textContent = agentPermissionsText(a);
    b.append(name, sub);
    if (a.id === AppState.agent) {
      const check = document.createElement('span');
      check.className = 'agent-picker-check';
      check.textContent = '✓';
      b.appendChild(check);
    }
    b.onclick = () => selectAgent(a.id);
    box.appendChild(b);
  });
  if (!AppState.agents.length) {
    box.innerHTML =
      '<div class="chat-history-empty">אין אג׳נטים זמינים</div>';
  }
}

function toggleAgentPicker(open) {
  const sheet = document.getElementById('agentPickerSheet');
  const backdrop = document.getElementById('agentPickerBackdrop');
  const show = open === undefined
    ? sheet.classList.contains('hidden') : open;
  sheet.classList.toggle('hidden', !show);
  backdrop.classList.toggle('hidden', !show);
  if (show) renderAgentPicker();
}

/* מעבר אג'נט, מהשיחה או מההגדרות: שיחה חדשה, בלי session
   של אג'נט אחר, וניקוי זיכרון מודל בשרת. */
function selectAgent(agentId) {
  toggleAgentPicker(false);
  const agent = AppState.agents.find(a => a.id === agentId);
  if (!agent) return;
  if (agent.id === AppState.agent) return;
  AppState.agent = agent.id;
  AppState.agentName = agent.name;
  AppState.session = 'web-' + Date.now();
  clearAttachment();
  document.getElementById('messagesContainer').innerHTML =
    '<div class="empty-chat">שלום! אני ' +
    escapeHtml(agent.name) + '. שיחה חדשה מוכנה.</div>';
  resetModelContext('agent');
  showToast('האג׳נט הפעיל: ' + agent.name);
  renderAgents(AppState.agents);
  loadHistory();
  if (isMobile()) toggleSidebar(false);
}

function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = String(text == null ? '' : text);
  return div.innerHTML;
}

/* רשימה בהגדרות: לחיצה בוחרת, כפתור עריכה פותח חלון עריכה */
function renderAgentSettingsList() {
  const box = document.getElementById('agentList');
  if (!box) return;
  box.innerHTML = '';
  AppState.agents.forEach(a => {
    const row = document.createElement('div');
    row.className = 'agent-row';
    const main = document.createElement('button');
    main.type = 'button';
    main.className = 'menu-row agent-row-main';
    main.innerHTML = '<div class="menu-row-main"><div>' +
      '<div class="row-title"></div><div class="row-sub"></div>' +
      '</div></div>' +
      (a.id === AppState.agent ? '<span>✓</span>' : '');
    main.querySelector('.row-title').textContent = a.name;
    main.querySelector('.row-sub').textContent =
      agentPermissionsText(a);
    main.onclick = () => {
      selectAgent(a.id);
      closeSettings();
    };
    const edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'agent-edit-btn';
    edit.textContent = 'עריכה';
    edit.onclick = () => openAgentEdit(a.id);
    row.append(main, edit);
    box.appendChild(row);
  });
  if (!AppState.agents.length) {
    box.innerHTML =
      '<div class="chat-history-empty">אין אג׳נטים זמינים</div>';
  }
}

/* Temperature ריק = null, ברירת מחדל מנוע; אחרת 0..2 */
function readTemperature(id) {
  const raw = document.getElementById(id).value.trim();
  if (!raw) return null;
  const value = Number(raw);
  return Number.isFinite(value) && value >= 0 && value <= 2
    ? value : undefined;
}

/* הרשאות בטופס: read_scope=system רק ל-readonly, כמו בשרת */
function syncScopeSelect(profileId, scopeId) {
  const profile = document.getElementById(profileId);
  const scope = document.getElementById(scopeId);
  if (!profile || !scope) return;
  const readonly = profile.value === 'readonly';
  scope.disabled = !readonly;
  if (!readonly) scope.value = 'sandbox';
}

/* ---- חלון יצירה ---- */
let agentTemplates = [];
async function openAgentCreate() {
  openSettingsView('agent-create', 'יצירת אג׳נט');
  syncScopeSelect('newAgentProfile', 'newAgentScope');
  try {
    const data = await apiGet('/api/agents/templates');
    agentTemplates = data.templates || [];
    const select = document.getElementById('newAgentTemplate');
    const current = select.value;
    select.innerHTML = '<option value="">בלי תבנית, אישיות חופשית</option>';
    agentTemplates.forEach(t => {
      const option = document.createElement('option');
      option.value = t.id;
      option.textContent = 'תבנית: ' + t.name;
      select.appendChild(option);
    });
    select.value = current;
  } catch (e) {
    /* בלי תבניות עדיין אפשר ליצור עם אישיות חופשית */
    agentTemplates = [];
  }
}

function applyAgentTemplate() {
  const id = document.getElementById('newAgentTemplate').value;
  const template = agentTemplates.find(t => t.id === id);
  if (!template) return;
  document.getElementById('newAgentPersonality').value =
    template.personality || '';
  document.getElementById('newAgentRoot').checked =
    !!template.root_capable;
  document.getElementById('newAgentProfile').value =
    template.tool_profile || 'standard';
  document.getElementById('newAgentScope').value =
    template.read_scope || 'sandbox';
  document.getElementById('newAgentTemperature').value =
    template.temperature == null ? '' : template.temperature;
  syncScopeSelect('newAgentProfile', 'newAgentScope');
  const nameInput = document.getElementById('newAgentName');
  if (!nameInput.value.trim()) nameInput.value = template.name;
  const idInput = document.getElementById('newAgentId');
  if (!idInput.value.trim() &&
      !AppState.agents.some(a => a.id === template.id)) {
    idInput.value = template.id;
  }
}

async function createAgent() {
  const id = document.getElementById('newAgentId').value.trim();
  const name = document.getElementById('newAgentName').value.trim();
  const personality =
    document.getElementById('newAgentPersonality').value;
  if (!id || !name) { showToast('צריך מזהה ושם לאג׳נט'); return; }
  const temperature = readTemperature('newAgentTemperature');
  if (temperature === undefined) {
    showToast('Temperature חייב להיות בין 0 ל־2'); return;
  }
  const btn = document.getElementById('createAgentBtn');
  btn.disabled = true;
  try {
    const data = await apiPost('/api/agents/create', {
      id, name, personality,
      root_capable: document.getElementById('newAgentRoot').checked,
      tool_profile: document.getElementById('newAgentProfile').value,
      read_scope: document.getElementById('newAgentScope').value,
      temperature,
      template: document.getElementById('newAgentTemplate').value ||
        null,
    });
    if (!data.created) {
      showToast('היצירה נכשלה: ' + (data.error || 'שגיאה'));
      return;
    }
    showToast('האג׳נט נוצר: ' + name);
    ['newAgentId', 'newAgentName', 'newAgentPersonality',
     'newAgentTemperature']
      .forEach(field => { document.getElementById(field).value = ''; });
    document.getElementById('newAgentTemplate').value = '';
    document.getElementById('newAgentRoot').checked = false;
    await refreshSettings();
    openSettingsView('agents', 'ניהול אג׳נטים');
    selectAgent(id);
  } catch (e) {
    showToast('היצירה נכשלה, החיבור לשרת נכשל');
  } finally {
    btn.disabled = false;
  }
}

/* ---- חלון עריכה ---- */
let editingAgentId = null;

function renderEditAgentOptions() {
  const select = document.getElementById('editAgentSelect');
  if (!select) return;
  const current = editingAgentId || select.value;
  select.innerHTML = '';
  AppState.agents.forEach(a => {
    const option = document.createElement('option');
    option.value = a.id;
    option.textContent = a.name + ' (' + a.id + ')';
    select.appendChild(option);
  });
  if (AppState.agents.some(a => a.id === current)) {
    select.value = current;
  }
}

async function openAgentEdit(agentId) {
  openSettingsView('agent-edit', 'עריכת אג׳נט');
  renderEditAgentOptions();
  const target = agentId || AppState.agent ||
    (AppState.agents[0] && AppState.agents[0].id);
  if (target) await loadAgentForEdit(target);
}

async function loadAgentForEdit(agentId) {
  editingAgentId = agentId;
  const select = document.getElementById('editAgentSelect');
  if (select) select.value = agentId;
  try {
    const data = await apiGet('/api/agents/detail?agent=' +
      encodeURIComponent(agentId));
    const a = data.agent;
    if (!a) throw new Error(data.error || 'no agent');
    document.getElementById('editAgentName').value = a.name || '';
    document.getElementById('editAgentPersonality').value =
      a.personality || '';
    document.getElementById('editAgentMemory').value =
      a.memory || '';
    document.getElementById('editAgentRoot').checked =
      !!a.root_capable;
    document.getElementById('editAgentProfile').value =
      a.tool_profile || 'standard';
    document.getElementById('editAgentScope').value =
      a.read_scope || 'sandbox';
    document.getElementById('editAgentTemperature').value =
      a.temperature == null ? '' : a.temperature;
    syncScopeSelect('editAgentProfile', 'editAgentScope');
    const deleteBtn = document.getElementById('deleteAgentBtn');
    const note = document.getElementById('deleteAgentNote');
    const protectedAgent = a.default || AppState.agents.length <= 1;
    deleteBtn.disabled = protectedAgent;
    note.textContent = a.default
      ? 'אג׳נט ברירת המחדל מוגן ממחיקה'
      : (AppState.agents.length <= 1
        ? 'האג׳נט האחרון מוגן ממחיקה' : '');
  } catch (e) {
    showToast('טעינת האג׳נט לעריכה נכשלה');
  }
}

async function saveAgentEdit() {
  if (!editingAgentId) return;
  const name = document.getElementById('editAgentName').value.trim();
  if (!name) { showToast('צריך שם לאג׳נט'); return; }
  const temperature = readTemperature('editAgentTemperature');
  if (temperature === undefined) {
    showToast('Temperature חייב להיות בין 0 ל־2'); return;
  }
  const btn = document.getElementById('saveAgentBtn');
  btn.disabled = true;
  try {
    const data = await apiPost('/api/agents/update', {
      id: editingAgentId,
      name,
      personality:
        document.getElementById('editAgentPersonality').value,
      memory: document.getElementById('editAgentMemory').value,
      root_capable: document.getElementById('editAgentRoot').checked,
      tool_profile: document.getElementById('editAgentProfile').value,
      read_scope: document.getElementById('editAgentScope').value,
      temperature,
    });
    if (!data.updated) {
      showToast('השמירה נכשלה: ' + (data.error || 'שגיאה'));
      return;
    }
    showToast('האג׳נט נשמר: ' + name);
    const wasActive = editingAgentId === AppState.agent;
    await refreshSettings();
    if (wasActive) {
      AppState.agentName = name;
      renderAgentPicker();
      /* אישיות/זיכרון השתנו: מנקים זיכרון מודל, השיחה הבאה
         קוראת את החדש מהדיסק. */
      resetModelContext('agent');
    }
    openSettingsView('agents', 'ניהול אג׳נטים');
  } catch (e) {
    showToast('השמירה נכשלה, החיבור לשרת נכשל');
  } finally {
    btn.disabled = false;
  }
}

function openDeleteAgentConfirm() {
  if (!editingAgentId) return;
  const agent = AppState.agents.find(a => a.id === editingAgentId);
  document.getElementById('deleteAgentTitle').textContent =
    'למחוק את ' + (agent ? agent.name : editingAgentId) + '?';
  document.getElementById('deleteAgentBackdrop')
    .classList.remove('hidden');
  document.getElementById('deleteAgentSheet')
    .classList.remove('hidden');
}

function closeDeleteAgentConfirm() {
  document.getElementById('deleteAgentBackdrop')
    .classList.add('hidden');
  document.getElementById('deleteAgentSheet')
    .classList.add('hidden');
}

async function confirmDeleteAgent() {
  if (!editingAgentId) return;
  const agentId = editingAgentId;
  const wasActive = agentId === AppState.agent;
  closeDeleteAgentConfirm();
  try {
    const data = await apiPost('/api/agents/delete', {id: agentId});
    if (!data.deleted) {
      showToast('המחיקה נכשלה: ' + (data.error || 'שגיאה'));
      return;
    }
    showToast('האג׳נט נמחק');
    editingAgentId = null;
    await refreshSettings();
    /* renderAgents כבר העביר אותנו לאג'נט שנשאר אם הפעיל נמחק */
    if (wasActive) loadHistory();
    openSettingsView('agents', 'ניהול אג׳נטים');
  } catch (e) {
    showToast('המחיקה נכשלה, החיבור לשרת נכשל');
  }
}
