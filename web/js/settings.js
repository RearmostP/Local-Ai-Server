/* הגדרות מחוברות: חומרה אמיתית ואג'נטים. מנועים ב-js/engines.js */
function openSettings() {
  if (isMobile()) toggleSidebar(false);
  document.getElementById('settingsOverlay').classList.add('open');
  openSettingsView('home', 'הגדרות');
  refreshSettings();
}
function closeSettings() {
  /* סוגרים רק את סיבת החומרה: מעקב הדלקה/טעינה ממשיך גם כשההגדרות סגורות */
  stopSettingsPolling('hardware');
  document.getElementById('settingsOverlay').classList.remove('open');
}
function openSettingsView(viewId, title) {
  AppState.settingsView = viewId;
  document.getElementById('settingsTitle').textContent = title;
  document.querySelectorAll('.settings-view').forEach(v => v.classList.add('hidden'));
  document.getElementById('view-' + viewId).classList.remove('hidden');
  if (viewId !== 'home') refreshSettings();
  /* מוניטור חומרה חי: ריענון כל 2 שניות רק כשהוא פתוח */
  if (viewId === 'hardware') startSettingsPolling('hardware');
  else stopSettingsPolling('hardware');
}
/* Polling אחד בלבד לכל הממשק. סיבות: 'hardware' כשהמוניטור פתוח,
   'engine' בזמן הדלקת מנוע מהממשק הזה (js/engines.js), ו-'loading'
   כשסטטוס מהשרת מראה מנוע טוען — גם אם הטעינה התחילה מפעולה
   אחרת. הטיימר רץ כל עוד יש סיבה אחת לפחות, אז הדלקה מעל
   מוניטור פתוח לא מכפילה בקשות. */
const settingsPollReasons = new Set();
function startSettingsPolling(reason) {
  settingsPollReasons.add(reason);
  if (!AppState.hardwareTimer) {
    AppState.hardwareTimer = setInterval(refreshSettings, 2000);
  }
}
function stopSettingsPolling(reason) {
  settingsPollReasons.delete(reason);
  if (!settingsPollReasons.size && AppState.hardwareTimer) {
    clearInterval(AppState.hardwareTimer);
    AppState.hardwareTimer = null;
  }
}
function syncLoadingPolling() {
  /* נקרא רק אחרי סטטוס מוצלח מהשרת: כל עוד מנוע כלשהו
     ב-loading ממשיכים לעקוב, גם אם ה-POST שהתחיל את הטעינה
     כבר חזר (או שהטעינה התחילה מפעולה אחרת לגמרי). עוצרים
     רק כשסטטוס מוצלח מראה שאין יותר loading; כשל ריענון
     לא עוצר, כי הוא לא מוכיח שהטעינה הסתיימה. */
  const anyLoading = Object.values(AppState.engines || {})
    .some(e => e && e.state === 'loading');
  if (anyLoading) startSettingsPolling('loading');
  else stopSettingsPolling('loading');
}
function settingsBack() {
  if (AppState.settingsView === 'home') closeSettings();
  else openSettingsView('home', 'הגדרות');
}
function setBar(id, pct){
  const el = document.getElementById(id);
  if (el) el.style.width = Math.max(0, Math.min(100, pct)) + '%';
}
function setText(id, text){
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}
function clearHardware() {
  /* כשל/אין מדידה: לא משאירים מספרים ישנים על המסך */
  setText('vramVal', 'לא נמדד');
  setBar('vramBar', 0);
  setText('gpuLoad', 'לא נמדד');
  setBar('gpuBar', 0);
  setText('ramVal', 'לא נמדד');
  setBar('ramBar', 0);
  renderCpu(null);
}
/* הגנת חפיפה: ריענון אחד בכל רגע. קריאה בזמן ריענון מסמנת עוד
   סבב אחד אחריו ומחכה לו, כדי שמי שמחכה לאימות (הדלקה/פריקה)
   לא יקבל מצב מלפני הפעולה שלו. מחזיר true רק אם הסבב הצליח. */
let refreshPromise = null;
let refreshQueued = false;
let refreshOk = false;
async function refreshSettings(){
  if (refreshPromise) {
    refreshQueued = true;
    await refreshPromise;
    return refreshOk;
  }
  refreshPromise = (async () => {
    do {
      refreshQueued = false;
      refreshOk = await refreshSettingsOnce();
    } while (refreshQueued);
  })();
  try {
    await refreshPromise;
    return refreshOk;
  } finally {
    refreshPromise = null;
  }
}
async function refreshSettingsOnce(){
  try {
    const [status, memory, agents] = await Promise.all([
      apiGet('/api/status'), apiGet('/api/memory'), apiGet('/api/agents'),
    ]);
    AppState.engines = status || {};
    syncLoadingPolling();
    renderEngines();
    renderAgents(agents.agents || []);
    setText('connStatus', 'מחובר');
    /* VRAM: "used MiB, total MiB". בלי התאמה = לא נמדד, לא ערך ישן */
    const vram = String(memory.vram_total || '');
    const m = vram.match(/([\d,]+)\s*MiB,\s*([\d,]+)\s*MiB/);
    const vramUsed = m ? parseInt(m[1].replace(/,/g,''), 10) : NaN;
    const vramTotal = m ? parseInt(m[2].replace(/,/g,''), 10) : NaN;
    if (vramTotal > 0) {
      setText('vramVal', (vramUsed/1024).toFixed(1) + ' / ' +
        (vramTotal/1024).toFixed(1) + ' GB');
      setBar('vramBar', vramUsed / vramTotal * 100);
      setText('gpuLoad', Math.round(vramUsed / vramTotal * 100) + '% VRAM');
      setBar('gpuBar', vramUsed / vramTotal * 100);
    } else {
      setText('vramVal', 'לא נמדד');
      setBar('vramBar', 0);
      setText('gpuLoad', 'לא נמדד');
      setBar('gpuBar', 0);
    }
    /* RAM: MemTotal / MemAvailable בקילובייט */
    const ram = memory.ram || {};
    const totalKb = parseInt(String(ram.MemTotal || '').replace(/\D/g,''), 10);
    const availKb = parseInt(String(ram.MemAvailable || '').replace(/\D/g,''), 10);
    if (totalKb && availKb) {
      const usedGb = (totalKb - availKb) / 1024 / 1024;
      const totalGb = totalKb / 1024 / 1024;
      setText('ramVal', usedGb.toFixed(1) + ' / ' + totalGb.toFixed(1) + ' GB');
      setBar('ramBar', usedGb / totalGb * 100);
    } else {
      setText('ramVal', 'לא נמדד');
      setBar('ramBar', 0);
    }
    renderCpu(memory.cpu);
    return true;
  } catch (e) {
    /* apiGet זורק על שגיאת HTTP: לא "מחובר", בלי חומרה/מנועים ישנים.
       סיבת 'loading' לא נסגרת כאן: כשל לא מוכיח שהטעינה
       הסתיימה, וה-polling ינסה שוב עד סטטוס מוצלח. */
    setText('connStatus', 'לא מחובר');
    AppState.engines = {};
    renderEngines();
    clearHardware();
    return false;
  }
}
function renderCpu(cpu){
  /* CPU אמיתי מ-/proc/stat בשרת: אחוז כולל, ליבות, טמפרטורה */
  const box = document.getElementById('cpuCores');
  if (!cpu || typeof cpu.percent !== 'number') {
    setText('cpuLoad', 'לא נמדד');
    setBar('cpuBar', 0);
    if (box) box.innerHTML = '';
    setText('cpuSub', '');
    return;
  }
  const pct = Math.round(cpu.percent);
  const temp = typeof cpu.temp_c === 'number'
    ? ' · ' + Math.round(cpu.temp_c) + '°C' : '';
  setText('cpuLoad', pct + '%' + temp);
  setBar('cpuBar', cpu.percent);
  const cores = Array.isArray(cpu.cores) ? cpu.cores : [];
  if (box) {
    /* בונים מחדש רק כשמספר הליבות משתנה, אחרת מעדכנים גובה */
    if (box.children.length !== cores.length) {
      box.innerHTML = '';
      cores.forEach(() => {
        const bar = document.createElement('div');
        bar.className = 'cpu-core';
        box.appendChild(bar);
      });
    }
    cores.forEach((corePct, i) => {
      box.children[i].style.height =
        Math.max(10, Math.min(100, corePct)) + '%';
      box.children[i].title = 'ליבה ' + i + ': ' + Math.round(corePct) + '%';
    });
  }
  setText('cpuSub', cores.length
    ? cores.length + ' ליבות · עמוסה ביותר ' +
      Math.round(Math.max(...cores)) + '%'
    : '');
}
function renderAgents(list){
  AppState.agents = list.filter(a => !a.root);
  const box = document.getElementById('agentList');
  if (!box) return;
  box.innerHTML = '';
  AppState.agents.forEach(a => {
    const b = document.createElement('button');
    b.className = 'menu-row';
    b.style.width = '100%';
    b.innerHTML = '<div class="menu-row-main"><div><div class="row-title"></div>' +
      '<div class="row-sub"></div></div></div>' +
      (a.id === AppState.agent ? '<span>✓</span>' : '');
    b.querySelector('.row-title').textContent = a.name;
    b.querySelector('.row-sub').textContent = a.root_capable ? 'כל הכלים · Root אפשרי' : 'כל הכלים';
    b.onclick = () => {
      if (a.id !== AppState.agent) {
        /* אג'נט חדש = שיחה חדשה: לא שולחים לו session של אג'נט אחר */
        AppState.session = 'web-' + Date.now();
        clearAttachment();
        document.getElementById('messagesContainer').innerHTML =
          '<div class="empty-chat">שיחה חדשה מוכנה.</div>';
      }
      AppState.agent = a.id;
      AppState.agentName = a.name;
      resetModelContext('agent');
      showToast('האג׳נט הפעיל: ' + a.name);
      renderAgents(list);
      loadHistory();
    };
    box.appendChild(b);
  });
}
async function checkConnection(){
  await refreshSettings();
  showToast('מצב חיבור: ' + document.getElementById('connStatus').textContent);
}

/* יצירת אג'נט חדש: אישיות נפרדת, תיקייה משלו בשרת */
async function createAgent() {
  const id = document.getElementById('newAgentId').value.trim();
  const name = document.getElementById('newAgentName').value.trim();
  const personality = document.getElementById('newAgentPersonality').value;
  const rootCapable = document.getElementById('newAgentRoot').checked;
  if (!id || !name) { showToast('צריך מזהה ושם לאג׳נט'); return; }
  try {
    const data = await apiPost('/api/agents/create',
      {id, name, personality, root_capable: rootCapable});
    if (data.created) {
      showToast('האג׳נט נוצר: ' + name);
      document.getElementById('newAgentId').value = '';
      document.getElementById('newAgentName').value = '';
      document.getElementById('newAgentPersonality').value = '';
      await refreshSettings();
    } else {
      showToast('היצירה נכשלה: ' + (data.error || 'שגיאה'));
    }
  } catch (e) { showToast('היצירה נכשלה, החיבור לשרת נכשל'); }
}
