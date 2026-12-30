/* סרגל צד, בחירת שיחה ומתג Root */
function applySidebarState() {
  const sb = document.getElementById('sidebar');
  const backdrop = document.getElementById('sidebarBackdrop');
  if (isMobile()) {
    sb.classList.remove('closed');
    sb.classList.toggle('open', AppState.sidebarOpen);
    backdrop.classList.toggle('hidden', !AppState.sidebarOpen);
  } else {
    backdrop.classList.add('hidden');
    sb.classList.remove('open');
    sb.classList.toggle('closed', !AppState.sidebarOpen);
  }
}
function toggleSidebar(forceState) {
  AppState.sidebarOpen = typeof forceState === 'boolean' ? forceState : !AppState.sidebarOpen;
  applySidebarState();
}
function selectChat(el) {
  document.querySelectorAll('.chat-item').forEach(b => b.classList.remove('active'));
  el.classList.add('active');
  if (isMobile()) toggleSidebar(false);
}
function toggleRootMode() {
  AppState.rootMode = !AppState.rootMode;
  document.getElementById('commandBar').classList.toggle('root-active', AppState.rootMode);
  document.getElementById('rootToggleBtn').classList.toggle('active', AppState.rootMode);
  showToast(AppState.rootMode ? 'מצב Root פעיל — פקודות בהרשאות מלאות' : 'מצב Root כובה');
}
