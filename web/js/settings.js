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
function renderEngines(){
  const basalt = engineState('Basalt') === 'loaded';
  const ollama = engineState('Ollama') === 'loaded';
  const active = basalt ? 'Basalt' : (ollama ? 'Ollama' : 'אין');
  setText('menuActiveEngine', active);
  document.getElementById('engineOllama').classList.toggle('active', ollama && !basalt);
  document.getElementById('engineBasalt').classList.toggle('active', basalt);
  setText('activeModelName',
    basalt ? 'Qwen4-35B-A3B (Basalt)' :
    ollama ? 'Ollama טעון' : 'אין מודל טעון כרגע');
}
async function setEngine(engine) {
  showToast('מדליק את ' + engine + '...');
  const data = await apiPost('/api/engine/start', {engine: engine.toLowerCase()});
  showToast(data.error ? ('שגיאה: ' + data.error) : (engine + ': ' + (data.state || 'בוצע')));
  refreshSettings();
}
async function unloadModel() {
  const active = engineState('Basalt') === 'loaded' ? 'basalt' : 'ollama';
  showToast('פורק את ' + active + '...');
  const data = await apiPost('/api/engine/stop', {engine: active});
  showToast(data.error ? ('שגיאה: ' + data.error) : 'המודל נפרק מה-VRAM');
  refreshSettings();
}
function loadModel(name) {
  /* qwen4 רץ ב-Basalt, הקודר ב-Ollama */
  setEngine(name.startsWith('qwen4') ? 'Basalt' : 'Ollama');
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
