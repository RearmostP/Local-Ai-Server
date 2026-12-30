/* שיחה: שליחה מדומה, צירוף קובץ, שיחה חדשה. בלי חיבור לשרת. */
function newChat() {
  document.getElementById('messagesContainer').innerHTML =
    '<div class="empty-chat">שיחה חדשה מוכנה.</div>';
  if (isMobile()) toggleSidebar(false);
}
function handleFileAttach(e) {
  const file = e.target.files && e.target.files[0];
  if (file) showToast('צורף קובץ: ' + file.name);
}
function sendMessage() {
  const input = document.getElementById('promptInput');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';

  const container = document.getElementById('messagesContainer');
  if (container.innerText.includes('שיחה חדשה מוכנה')) container.innerHTML = '';

  const userMsg = document.createElement('div');
  userMsg.className = 'msg-wrap user-row';
  userMsg.innerHTML = '<div class="user-bubble">' + escapeHtml(text) + '</div>';
  container.appendChild(userMsg);

  const thinking = document.createElement('div');
  thinking.className = 'msg-wrap thinking-row';
  thinking.innerHTML =
    '<span class="thinking-dot dot-1"></span>' +
    '<span class="thinking-dot dot-2"></span>' +
    '<span class="thinking-dot dot-3"></span>';
  container.appendChild(thinking);
  container.scrollTop = container.scrollHeight;

  setTimeout(() => {
    thinking.outerHTML =
      '<div class="msg-wrap"><div class="msg-text">הודעה התקבלה (' +
      (AppState.rootMode ? 'מצב Root' : 'מצב רגיל') +
      '): <span style="color:var(--text-secondary)">"' + escapeHtml(text) + '"</span></div></div>';
    container.scrollTop = container.scrollHeight;
  }, 1500);
}
