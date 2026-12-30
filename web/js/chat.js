/* שיחה אמיתית: שליחה לאג'נט, צירוף קובץ/תמונה, היסטוריה, שיחה חדשה */
const MAX_FILE = 2 * 1024 * 1024;
const TEXT_EXT = /\.(txt|md|json|csv|log|py|js|ts|html|css|xml|ya?ml|ini|toml|sh)$/i;
function fmtSize(n){
  if(n >= 1024*1024) return (n/1024/1024).toFixed(1) + ' MB';
  if(n >= 1024) return Math.round(n/1024) + ' KB';
  return n + ' B';
}
function scrollMessages(){
  const c = document.getElementById('messagesContainer');
  c.scrollTop = c.scrollHeight;
}
function addUserMessage(text){
  const c = document.getElementById('messagesContainer');
  const el = document.createElement('div');
  el.className = 'msg-wrap user-row';
  el.innerHTML = '<div class="user-bubble"></div>';
  el.firstChild.textContent = text;
  c.appendChild(el); scrollMessages();
}
function addAgentMessage(text){
  const c = document.getElementById('messagesContainer');
  const el = document.createElement('div');
  el.className = 'msg-wrap';
  el.innerHTML = '<div class="msg-text md"></div>';
  el.firstChild.innerHTML = markdown(text);
  c.appendChild(el); scrollMessages();
}
function newChat() {
  AppState.session = 'web-' + Date.now();
  document.getElementById('messagesContainer').innerHTML =
    '<div class="empty-chat">שיחה חדשה מוכנה.</div>';
  if (isMobile()) toggleSidebar(false);
  loadHistory();
}
function clearAttachment(){
  AppState.attachment = null;
  document.getElementById('attachChip').classList.add('hidden');
}
function handleFileAttach(e) {
  const f = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!f) return;
  if (f.size > MAX_FILE) { showToast('הקובץ גדול מדי, מקסימום 2MB'); return; }
  const done = (content_text, content_base64) => {
    AppState.attachment = {name: f.name, type: f.type || '', size: f.size,
                           content_text, content_base64};
    document.getElementById('attachName').textContent =
      '📎 ' + f.name + ' · ' + fmtSize(f.size);
    document.getElementById('attachChip').classList.remove('hidden');
    showToast('צורף קובץ: ' + f.name);
  };
  const isText = (f.type || '').startsWith('text/') || TEXT_EXT.test(f.name);
  const r = new FileReader();
  if (isText) {
    r.onload = () => {
      let t = String(r.result || '');
      if (t.length > 50000) t = t.slice(0, 50000) + '\n[התוכן נחתך ל-50000 תווים ראשונים]';
      done(t, null);
    };
    r.readAsText(f);
  } else {
    r.onload = () => done(null, String(r.result).split(',')[1] || '');
    r.readAsDataURL(f);
  }
}
function restoreInput(rawText, att) {
  /* כשל שליחה: הטקסט והקובץ חוזרים לשדה, לא צריך להקליד/לצרף שוב */
  const input = document.getElementById('promptInput');
  if (!input.value) input.value = rawText;
  if (att && !AppState.attachment) {
    AppState.attachment = att;
    document.getElementById('attachName').textContent =
      '📎 ' + att.name + ' · ' + fmtSize(att.size);
    document.getElementById('attachChip').classList.remove('hidden');
  }
}
async function sendMessage() {
  const input = document.getElementById('promptInput');
  const rawText = input.value;
  const text = rawText.trim();
  const att = AppState.attachment;
  if ((!text && !att) || AppState.sending) return;
  AppState.sending = true;
  input.value = '';
  clearAttachment();
  const c = document.getElementById('messagesContainer');
  if (c.innerText.includes('שיחה חדשה מוכנה')) c.innerHTML = '';
  addUserMessage(att ? (text ? text + '\n📎 ' + att.name : '📎 ' + att.name) : text);

  const thinking = document.createElement('div');
  thinking.className = 'msg-wrap thinking-row';
  thinking.innerHTML =
    '<span class="thinking-dot dot-1"></span>' +
    '<span class="thinking-dot dot-2"></span>' +
    '<span class="thinking-dot dot-3"></span>';
  c.appendChild(thinking); scrollMessages();
  const started = performance.now();
  try {
    const data = await apiPost('/api/chat', {
      agent: AppState.agent, session: AppState.session,
      text, root: AppState.rootMode, attachment: att || null,
    });
    thinking.remove();
    const secs = Math.max(1, Math.round((performance.now() - started) / 1000));
    const thought = document.createElement('div');
    thought.className = 'msg-wrap thought-line';
    thought.textContent = 'Thought for ' + secs + 's';
    c.appendChild(thought);
    if (data.reply) {
      addAgentMessage(data.reply);
      loadHistory();
    } else {
      restoreInput(rawText, att);
      addAgentMessage('לא התקבלה תשובה מהאג׳נט. ' + (data.error || 'נסה שוב.') +
        ' הטקסט והקובץ הוחזרו לשדה.');
    }
  } catch (err) {
    thinking.remove();
    restoreInput(rawText, att);
    addAgentMessage('החיבור לשרת נכשל. בדוק ש-Tailscale דלוק ונסה שוב.' +
      ' הטקסט והקובץ הוחזרו לשדה.');
  } finally {
    AppState.sending = false;
  }
}
/* היסטוריה אמיתית מה-sessions של האג'נט */
async function loadHistory(){
  try {
    const data = await apiGet('/api/sessions?agent=' + encodeURIComponent(AppState.agent));
    const box = document.getElementById('chatHistory');
    box.innerHTML = '<div class="chat-history-label">היסטוריה</div>';
    (data.sessions || []).slice(0, 30).forEach(s => {
      const b = document.createElement('button');
      b.className = 'chat-item' + (s.id === AppState.session ? ' active' : '');
      b.textContent = s.title || s.id;
      b.title = 'לחיצה ארוכה למחיקה';
      attachLongPress(b, s);
      box.appendChild(b);
    });
  } catch (e) { /* היסטוריה לא זמינה, השיחה ממשיכה */ }
}
async function selectChat(el, sessionId) {
  document.querySelectorAll('.chat-item').forEach(b => b.classList.remove('active'));
  if (el) el.classList.add('active');
  if (isMobile()) toggleSidebar(false);
  if (!sessionId) return;
  AppState.session = sessionId;
  try {
    const data = await apiGet('/api/session?agent=' + encodeURIComponent(AppState.agent) +
                              '&session=' + encodeURIComponent(sessionId));
    const c = document.getElementById('messagesContainer');
    c.innerHTML = '';
    (data.messages || []).forEach(m => {
      if (m.role === 'user') addUserMessage(m.content);
      else if (m.role === 'assistant') addAgentMessage(m.content);
    });
    if (!c.children.length) c.innerHTML = '<div class="empty-chat">שיחה ריקה.</div>';
  } catch (e) { showToast('טעינת השיחה נכשלה'); }
}

/* לחיצה ארוכה על שיחה בהיסטוריה: אישור מחיקה, נמחק גם מהדיסק */
let pendingDelete = null;
function attachLongPress(el, session) {
  let timer = null, longPressed = false, startX = 0, startY = 0;
  const cancel = () => { clearTimeout(timer); el.classList.remove('pressing'); };
  el.addEventListener('pointerdown', e => {
    longPressed = false; startX = e.clientX; startY = e.clientY;
    el.classList.add('pressing');
    timer = setTimeout(() => {
      longPressed = true;
      el.classList.remove('pressing');
      if (navigator.vibrate) navigator.vibrate(30);
      openDeleteConfirm(session);
    }, 550);
  });
  el.addEventListener('pointermove', e => {
    if (Math.abs(e.clientX - startX) > 10 || Math.abs(e.clientY - startY) > 10) cancel();
  });
  el.addEventListener('pointerup', cancel);
  el.addEventListener('pointercancel', cancel);
  el.addEventListener('pointerleave', cancel);
  el.addEventListener('contextmenu', e => e.preventDefault());
  el.addEventListener('click', e => {
    if (longPressed) { e.preventDefault(); longPressed = false; return; }
    selectChat(el, session.id);
  });
}
function openDeleteConfirm(session) {
  pendingDelete = session;
  document.getElementById('deleteChatTitle').textContent = session.title || session.id;
  document.getElementById('deleteBackdrop').classList.remove('hidden');
  document.getElementById('deleteSheet').classList.remove('hidden');
}
function closeDeleteConfirm() {
  pendingDelete = null;
  document.getElementById('deleteBackdrop').classList.add('hidden');
  document.getElementById('deleteSheet').classList.add('hidden');
}
async function confirmDeleteChat() {
  if (!pendingDelete) return;
  const session = pendingDelete;
  closeDeleteConfirm();
  try {
    const data = await apiPost('/api/session/delete',
      {agent: AppState.agent, session: session.id});
    if (data.deleted) {
      showToast('השיחה נמחקה');
      if (AppState.session === session.id) {
        AppState.session = 'web-' + Date.now();
        document.getElementById('messagesContainer').innerHTML =
          '<div class="empty-chat">שיחה חדשה מוכנה.</div>';
      }
      loadHistory();
    } else {
      showToast('המחיקה נכשלה: ' + (data.error || 'שגיאה'));
    }
  } catch (e) { showToast('המחיקה נכשלה, החיבור לשרת נכשל'); }
}
