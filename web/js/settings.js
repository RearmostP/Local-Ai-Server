/* הגדרות מחוברות: חומרה אמיתית, מנועים, אג'נטים */
function openSettings() {
  if (isMobile()) toggleSidebar(false);
  document.getElementById('settingsOverlay').classList.add('open');
  openSettingsView('home', 'הגדרות');
  refreshSettings();
}
function closeSettings() {
  document.getElementById('settingsOverlay').classList.remove('open');
}
function openSettingsView(viewId, title) {
  AppState.settingsView = viewId;
  document.getElementById('settingsTitle').textContent = title;
  document.querySelectorAll('.settings-view').forEach(v => v.classList.add('hidden'));
  document.getElementById('view-' + viewId).classList.remove('hidden');
  if (viewId !== 'home') refreshSettings();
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
async function refreshSettings(){
  try {
    const [status, memory, agents] = await Promise.all([
      apiGet('/api/status'), apiGet('/api/memory'), apiGet('/api/agents'),
    ]);
    AppState.engines = status || {};
    renderEngines();
    renderAgents(agents.agents || []);
    setText('connStatus', 'מחובר');
    /* VRAM: "used MiB, total MiB" */
    const vram = String(memory.vram_total || '');
    const m = vram.match(/([\d,]+)\s*MiB,\s*([\d,]+)\s*MiB/);
    if (m) {
      const used = parseInt(m[1].replace(/,/g,''), 10);
      const total = parseInt(m[2].replace(/,/g,''), 10);
      setText('vramVal', (used/1024).toFixed(1) + ' / ' + (total/1024).toFixed(1) + ' GB');
      setBar('vramBar', used / total * 100);
      setText('gpuLoad', Math.round(used / total * 100) + '% VRAM');
      setBar('gpuBar', used / total * 100);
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
    }
    /* CPU לא נמדד ב-API, לא ממציאים מספר */
    setText('cpuLoad', 'לא נמדד');
    setBar('cpuBar', 0);
  } catch (e) {
    setText('connStatus', 'לא מחובר');
  }
}
function engineState(name){
  const e = AppState.engines[name.toLowerCase()];
  return e ? e.state : 'off';
}
function engineRunning(e){
  /* מנוע פועל = השירות למעלה או בטעינה, גם בלי מודל טעון */
  return !!(e && (e.up || e.state === 'loaded' || e.state === 'loading'));
}
function renderEngines(){
  /* מצב אמיתי מהשרת: loaded רק כשמודל באמת ב-VRAM */
  const basalt = AppState.engines.basalt || {};
  const ollama = AppState.engines.ollama || {};
  const basaltLoaded = basalt.state === 'loaded';
  const ollamaLoaded = ollama.state === 'loaded';
  const basaltRunning = engineRunning(basalt);
  const ollamaRunning = engineRunning(ollama);
  /* המנוע הפעיל מודגש בלבן: טעון קודם, אחרת מי שפועל */
  const loadingId = basalt.state === 'loading' ? 'basalt' :
    ollama.state === 'loading' ? 'ollama' : null;
  const activeId = loadingId || (basaltLoaded ? 'basalt' : ollamaLoaded ? 'ollama' :
    basaltRunning ? 'basalt' : ollamaRunning ? 'ollama' : null);
  const active = activeId === 'basalt' ? 'Basalt' :
    activeId === 'ollama' ? 'Ollama' : 'אין';
  setText('menuActiveEngine', active);
  document.getElementById('engineOllama').classList.toggle('active', activeId === 'ollama');
  document.getElementById('engineBasalt').classList.toggle('active', activeId === 'basalt');
  setText('activeModelName',
    loadingId ? ('טוען את ' + (loadingId === 'basalt' ? 'Basalt' : 'Ollama') + '...') :
    basaltLoaded ? (basalt.model || 'Basalt') :
    ollamaLoaded ? (ollama.model || 'Ollama') : 'אין מודל טעון כרגע');
  /* ברירת מחדל: המנוע הפעיל */
  if (!AppState.selectedEngine && activeId) AppState.selectedEngine = activeId;
  renderModelList();
}
function renderModelList(){
  /* רק מודלים של המנוע הנבחר, ורק כשהוא פועל */
  const box = document.getElementById('modelList');
  if (!box) return;
  box.innerHTML = '';
  const id = AppState.selectedEngine;
  const label = id === 'basalt' ? 'Basalt' : id === 'ollama' ? 'Ollama' : '';
  const e = id ? (AppState.engines[id] || {}) : {};
  if (id && e.state === 'loading' && !(e.models || []).length) {
    box.innerHTML = '<div class="model-row"><div class="model-name">טוען את ' +
      label + '...</div></div>';
    return;
  }
  if (!id || !engineRunning(e)) {
    box.innerHTML = '<div class="model-row"><div class="model-name">' +
      (label ? label + ' כבוי כרגע' : 'אין מנוע פועל כרגע') + '</div></div>';
    return;
  }
  (e.models || []).forEach(name => {
    const row = document.createElement('div');
    row.className = 'model-row';
    const title = document.createElement('div');
    title.className = 'model-name mono';
    title.textContent = name + ' · ' + label;
    const btn = document.createElement('button');
    btn.className = 'load-btn';
    btn.textContent = (e.model === name) ? 'Loaded' : 'Load';
    btn.disabled = (e.model === name);
    btn.onclick = () => loadModel(id, name);
    row.appendChild(title);
    row.appendChild(btn);
    box.appendChild(row);
  });
  if (!box.children.length) {
    box.innerHTML = '<div class="model-row"><div class="model-name">אין מודלים זמינים ב־' + label + '</div></div>';
  }
}
async function startEngine(engine, model) {
  if (AppState.engineBusy) {
    return {ok: false, state: engineState(engine),
            error: 'פעולת מנוע כבר רצה, המתן לסיומה'};
  }
  AppState.engineBusy = true;
  /* טעינה יכולה לקחת דקות: לא סומכים רק על תשובת ה-POST.
     עוקבים אחרי /api/status תוך כדי, ובסוף בודקים סטטוס אמיתי
     לפני שמציגים שגיאה — המנוע יכול לעלות גם אם ה-POST נכשל. */
  const poll = setInterval(refreshSettings, 2000);
  let data;
  try {
    data = await apiPost('/api/engine/start', {engine, model});
  } catch (e) {
    data = {error: 'החיבור לשרת נכשל'};
  } finally {
    clearInterval(poll);
  }
  try {
    await refreshSettings();
    const state = engineState(engine);
    if (state === 'loaded' || state === 'loading') {
      const e = AppState.engines[engine] || {};
      return {ok: true, state, model: e.model || model};
    }
    return {ok: false, state, error: data.error || 'המנוע לא עלה'};
  } finally {
    AppState.engineBusy = false;
  }
}
async function setEngine(engine) {
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  const id = engine.toLowerCase();
  AppState.selectedEngine = id;
  const e = AppState.engines[id] || {};
  if (e.state === 'loaded') { renderEngines(); return; }
  /* הדגשה לבנה עוברת מיד בלחיצה, עם מצב טוען */
  AppState.engines[id] = Object.assign({}, e, {state: 'loading', up: true});
  renderEngines();
  const model = (e.models || [])[0] || null;
  showToast('מדליק את ' + engine + '...');
  const result = await startEngine(id, model);
  showToast(result.ok
    ? (engine + ': ' + (result.state === 'loading' ? 'טוען...' : 'נטען'))
    : ('שגיאה: ' + result.error));
}
async function unloadModel() {
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  const basalt = AppState.engines.basalt || {};
  const ollama = AppState.engines.ollama || {};
  const active = basalt.state === 'loaded' || basalt.up ? 'basalt' :
    (ollama.state === 'loaded' || ollama.up ? 'ollama' : null);
  if (!active) { showToast('אין מודל טעון כרגע'); return; }
  AppState.engineBusy = true;
  try {
    showToast('פורק את ' + active + '...');
    const data = await apiPost('/api/engine/stop', {engine: active});
    showToast(data.error ? ('שגיאה: ' + data.error) : 'המודל נפרק מה-VRAM');
    await refreshSettings();
  } catch (e) {
    showToast('שגיאה: החיבור לשרת נכשל');
  } finally {
    AppState.engineBusy = false;
  }
}
async function loadModel(engine, name) {
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  showToast('טוען את ' + name + '...');
  const result = await startEngine(engine, name);
  showToast(result.ok
    ? (result.state === 'loading' ? ('טוען את ' + name + '...') : ('נטען: ' + (result.model || name)))
    : ('שגיאה: ' + result.error));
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
    b.querySelector('.row-sub').textContent = (a.tools || []).join(', ');
    b.onclick = () => {
      AppState.agent = a.id;
      AppState.agentName = a.name;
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
