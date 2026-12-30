/* הגדרות: ניווט בין חלונות, מנוע ומודלים מדומים */
function openSettings() {
  if (isMobile()) toggleSidebar(false);
  document.getElementById('settingsOverlay').classList.add('open');
  openSettingsView('home', 'הגדרות');
}
function closeSettings() {
  document.getElementById('settingsOverlay').classList.remove('open');
}
function openSettingsView(viewId, title) {
  AppState.settingsView = viewId;
  document.getElementById('settingsTitle').textContent = title;
  document.querySelectorAll('.settings-view').forEach(v => v.classList.add('hidden'));
  document.getElementById('view-' + viewId).classList.remove('hidden');
}
function settingsBack() {
  if (AppState.settingsView === 'home') closeSettings();
  else openSettingsView('home', 'הגדרות');
}
function setEngine(engine) {
  document.getElementById('menuActiveEngine').textContent = engine;
  document.getElementById('engineOllama').classList.toggle('active', engine === 'Ollama');
  document.getElementById('engineBasalt').classList.toggle('active', engine === 'Basalt');
  showToast('המנוע עבר ל-' + engine);
}
function unloadModel() {
  document.getElementById('activeModelName').textContent = 'אין מודל טעון כרגע';
  showToast('המודל נפרק מה-VRAM');
}
function loadModel(name) {
  document.getElementById('activeModelName').textContent = name;
  showToast('טוען את ' + name + '...');
}
