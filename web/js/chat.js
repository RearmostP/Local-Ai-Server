/* שיחה אמיתית: שליחה לאג'נט, צירוף קובץ/תמונה, היסטוריה, שיחה חדשה */
const MAX_FILE = 2 * 1024 * 1024;
const TEXT_EXT = /\.(txt|md|json|csv|log|py|js|ts|html|css|xml|ya?ml|ini|toml|sh)$/i;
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
/* העתקה ללוח: Clipboard API כשאפשר, נפילה ל-textarea זמני
   עם execCommand לדפדפנים/הקשרים בלי הרשאת clipboard. */
async function copyText(text){
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    throw new Error('clipboard unavailable');
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
    ta.remove();
    return ok;
  }
}
const COPY_ICON = '<svg class="icon-sm" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" viewBox="0 0 24 24"><rect x="9" y="9" width="11" ' +
  'height="11" rx="2"/><path stroke-linecap="round" ' +
  'd="M5 15V6a2 2 0 0 1 2-2h9"/></svg>';
const CHECK_ICON = '<svg class="icon-sm" fill="none" stroke="currentColor" ' +
  'stroke-width="2.2" viewBox="0 0 24 24"><path stroke-linecap="round" ' +
  'stroke-linejoin="round" d="m5 13 4 4L19 7"/></svg>';
function makeCopyButton(getText, label, className){
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = className;
  btn.title = label;
  btn.setAttribute('aria-label', label);
  btn.innerHTML = COPY_ICON;
  btn.onclick = async () => {
    const ok = await copyText(getText());
    if (!ok) { showToast('ההעתקה נכשלה'); return; }
    btn.innerHTML = CHECK_ICON;
    btn.classList.add('copied');
    showToast('הועתק');
    setTimeout(() => {
      btn.innerHTML = COPY_ICON;
      btn.classList.remove('copied');
    }, 1600);
  };
  return btn;
}
/* הודעת אג'נט חיה: נוצרת ריקה, הטקסט מתעדכן תוך כדי הזרמה,
   ובסוף finish מוסיף כפתורי העתקה. markdown בורח HTML קודם,
   אז רינדור חלקי בטוח גם באמצע מילה/בלוק קוד. */
function startAgentMessage(){
  const c = document.getElementById('messagesContainer');
  const el = document.createElement('div');
  el.className = 'msg-wrap';
  el.innerHTML = '<div class="msg-text md"></div>';
  const body = el.firstChild;
  c.appendChild(el);
  let renderQueued = false;
  return {
    el, body, text: '',
    setText(text){
      this.text = String(text == null ? '' : text);
      if (renderQueued) return;
      renderQueued = true;
      requestAnimationFrame(() => {
        renderQueued = false;
        body.innerHTML = markdown(this.text);
        scrollMessages();
      });
    },
    finish(text){
      this.text = String(text == null ? this.text : text);
      body.innerHTML = markdown(this.text);
      finishAgentMessage(el, body, this.text);
      scrollMessages();
    },
  };
}
function finishAgentMessage(el, body, text){
  /* כפתור העתקה לכל בלוק קוד: מעתיק את הקוד הגולמי בלבד,
     בלי תגיות הצביעה של highlight.js (textContent). */
  body.querySelectorAll('pre').forEach(pre => {
    const wrap = document.createElement('div');
    wrap.className = 'code-block';
    pre.parentNode.insertBefore(wrap, pre);
    wrap.appendChild(pre);
    wrap.appendChild(makeCopyButton(
      () => (pre.querySelector('code') || pre).textContent,
      'העתק קוד', 'copy-btn copy-code-btn'));
  });
  /* כפתור העתקת הודעה: מעתיק את הטקסט המקורי של האג'נט */
  const actions = document.createElement('div');
  actions.className = 'msg-actions';
  actions.appendChild(makeCopyButton(
    () => String(text == null ? '' : text),
    'העתק הודעה', 'copy-btn copy-msg-btn'));
  el.appendChild(actions);
}
function addAgentMessage(text){
  const msg = startAgentMessage();
  msg.finish(text);
}
/* מעבר שיחה/אג'נט/מנוע מנקה את זיכרון המודל בשרת.
   הפרומפט נבנה מהדיסק בכל תור, אז אין מה שיישאר מהשיחה הקודמת.
   הצלחה רק כשהשרת מאשר reset בלי brain_reset: false — תשובה
   עם reset: true אבל brain_reset: false אינה ניקוי מלא, והממשק
   לא מציג אותה ככזו. המעבר עצמו לא נכשל בגלל ניקוי, אבל
   המשתמש רואה שהניקוי לא אושר. מחזיר true/false. */
async function resetModelContext(reason) {
  let confirmed = false;
  try {
    const data = await apiPost('/api/context/reset', {
      agent: AppState.agent, session: AppState.session, reason});
    confirmed = !!(data && data.reset === true &&
      data.brain_reset !== false && !data.error);
  } catch (e) { confirmed = false; }
  if (!confirmed && reason !== 'engine') {
    /* במעבר מנוע מנהל המודלים מאפס בעצמו בהדלקה/כיבוי/חירום,
       והקריאה מכאן היא גיבוי; אחרי פריקה אין מוח לאפס, אז
       אזהרה שם הייתה מטעה. במעבר שיחה/אג'נט האזהרה אמיתית. */
    showToast('המעבר בוצע, אבל ניקוי זיכרון המודל לא אושר');
  }
  return confirmed;
}
function newChat() {
  AppState.session = 'web-' + Date.now();
  resetModelContext('new-conversation');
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
/* עצירת תשובה: לכל שליחה request_id שעובר עד המנוע. כפתור
   העצירה שולח אותו ל-/api/chat/stop, השרת סוגר את החיבור
   למוח, והזרם חוזר עם stopped והטקסט החלקי שכבר הופיע
   על המסך נשמר, עם "[התשובה נעצרה]" בסופו. */
const SEND_ICON = '<svg class="icon-sm" fill="none" stroke="currentColor" ' +
  'stroke-width="2.4" viewBox="0 0 24 24"><path stroke-linecap="round" ' +
  'stroke-linejoin="round" d="M13.5 4.5 21 12m0 0-7.5 7.5M21 12H3" /></svg>';
const STOP_ICON = '<svg class="icon-sm" viewBox="0 0 24 24" ' +
  'fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>';
function newRequestId() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return 'req-' + Date.now() + '-' +
    Math.random().toString(36).slice(2, 12);
}
function setSendingUi(sending, stopping) {
  const btn = document.getElementById('sendBtn');
  if (btn) {
    btn.innerHTML = sending ? STOP_ICON : SEND_ICON;
    btn.classList.toggle('stop-mode', !!sending);
    btn.title = sending ? 'עצור תשובה' : 'שלח';
    btn.disabled = !!stopping;
  }
}
function sendOrStop() {
  if (AppState.sending) stopResponse();
  else sendMessage();
}
async function stopResponse() {
  const current = AppState.currentRequest;
  if (!current || current.stopping) return;
  current.stopping = true;
  setSendingUi(true, true);
  try {
    const data = await apiPost('/api/chat/stop', {
      agent: current.agent, session: current.session,
      request_id: current.id,
    });
    if (data.cancelled) {
      showToast('עוצר את התשובה…');
      /* השרת אישר עצירה: הבקשה המקורית אמורה לחזור מיד עם
         stopped. אם היא לא חוזרת, מנתקים מקומית במקום
         להשאיר ממשק תקוע על אנימציית חשיבה. */
      current.abortTimer = setTimeout(() => {
        current.stoppedLocally = true;
        current.controller.abort();
      }, 10000);
      return;
    }
    throw new Error(data.error || 'stop refused');
  } catch (e) {
    /* עצירה בשרת נכשלה: לפחות הממשק עוצר. השיחה בשרת עלולה
       להשלים ולהישמר; ההיסטוריה תראה את האמת בריענון. */
    current.stoppedLocally = true;
    current.controller.abort();
  }
}
async function sendMessage() {
  const input = document.getElementById('promptInput');
  const rawText = input.value;
  const text = rawText.trim();
  const att = AppState.attachment;
  if ((!text && !att) || AppState.sending) return;
  if (!AppState.agent) {
    showToast('האג׳נט עוד לא נטען מהשרת, נסה שוב בעוד רגע');
    return;
  }
  const current = {
    id: newRequestId(), agent: AppState.agent,
    session: AppState.session, controller: new AbortController(),
    stopping: false, stoppedLocally: false, abortTimer: null,
  };
  AppState.currentRequest = current;
  AppState.sending = true;
  setSendingUi(true, false);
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
  /* אין כפתור עצירה ליד החשיבה; העצירה רק מכפתור השליחה
     בתחתית שהופך לעצירה בזמן תשובה. */
  c.appendChild(thinking); scrollMessages();
  const started = performance.now();
  /* הזרמה חיה: המילים מופיעות כשהמוח מקליד אותן. ההודעה
     נוצרת בדלתא הראשונה; עד אז שורת החשיבה על המסך. */
  let live = null;
  let partial = '';
  const toolStatus = document.createElement('span');
  toolStatus.className = 'thinking-tool';
  thinking.appendChild(toolStatus);
  try {
    const doneEvent = await apiPostStream('/api/chat', {
      agent: current.agent, session: current.session,
      text, root: AppState.rootMode, attachment: att || null,
      request_id: current.id, stream: true,
    }, {signal: current.controller.signal, onEvent: event => {
      if (event.type === 'delta' && event.text) {
        if (!live) { thinking.remove(); live = startAgentMessage(); }
        partial += event.text;
        live.setText(partial);
      } else if (event.type === 'tool') {
        toolStatus.textContent = 'משתמש בכלי: ' + (event.tool || '');
      }
    }});
    const data = (doneEvent && doneEvent.result) || {};
    thinking.remove();
    const secs = Math.max(1, Math.round((performance.now() - started) / 1000));
    const thought = document.createElement('div');
    thought.className = 'msg-wrap thought-line';
    thought.textContent = data.stopped
      ? 'נעצר אחרי ' + secs + 's'
      : 'Thought for ' + secs + 's';
    c.appendChild(thought);
    if (data.stopped) {
      const reply = data.reply || partial || '[התשובה נעצרה]';
      if (live) live.finish(reply); else addAgentMessage(reply);
      loadHistory();
    } else if (data.reply) {
      if (live) live.finish(data.reply);
      else addAgentMessage(data.reply);
      loadHistory();
    } else {
      restoreInput(rawText, att);
      addAgentMessage('לא התקבלה תשובה מהאג׳נט. ' + (data.error || 'נסה שוב.') +
        ' הטקסט והקובץ הוחזרו לשדה.');
    }
  } catch (err) {
    thinking.remove();
    if (err && err.name === 'AbortError' && current.stoppedLocally) {
      const secs = Math.max(1, Math.round((performance.now() - started) / 1000));
      const thought = document.createElement('div');
      thought.className = 'msg-wrap thought-line';
      thought.textContent = 'נעצר אחרי ' + secs + 's';
      c.appendChild(thought);
      const reply = partial
        ? partial + '\n\n[התשובה נעצרה]' : '[התשובה נעצרה]';
      if (live) live.finish(reply); else addAgentMessage(reply);
      loadHistory();
    } else {
      restoreInput(rawText, att);
      addAgentMessage('החיבור לשרת נכשל. בדוק ש-Tailscale דלוק ונסה שוב.' +
        ' הטקסט והקובץ הוחזרו לשדה.');
    }
  } finally {
    if (current.abortTimer) clearTimeout(current.abortTimer);
    if (AppState.currentRequest === current) AppState.currentRequest = null;
    AppState.sending = false;
    setSendingUi(false, false);
  }
}
/* היסטוריה אמיתית מה-sessions של האג'נט, עם חיפוש בכותרת ובתוכן */
let historyQuery = '';
let historySearchTimer = null;
function onChatSearch(value) {
  historyQuery = value.trim();
  clearTimeout(historySearchTimer);
  historySearchTimer = setTimeout(loadHistory, 250);
}
async function loadHistory(){
  if (!AppState.agent) return;
  try {
    const q = historyQuery ? '&q=' + encodeURIComponent(historyQuery) : '';
    const data = await apiGet('/api/sessions?agent=' +
      encodeURIComponent(AppState.agent) + q);
    const box = document.getElementById('chatHistory');
    box.innerHTML = '<div class="chat-history-label">היסטוריה</div>';
    const sessions = (data.sessions || []).slice(0, 30);
    if (!sessions.length) {
      const empty = document.createElement('div');
      empty.className = 'chat-history-empty';
      empty.textContent = historyQuery ? 'לא נמצאו שיחות' : 'אין שיחות עדיין';
      box.appendChild(empty);
    }
    sessions.forEach(s => {
      const b = document.createElement('button');
      b.className = 'chat-item' + (s.id === AppState.session ? ' active' : '');
      b.textContent = s.title || s.id;
      b.title = 'לחיצה ארוכה לשינוי שם או מחיקה';
      attachLongPress(b, s);
      box.appendChild(b);
    });
  } catch (e) {
    /* לא משאירים היסטוריה של אג'נט קודם על המסך בכשל */
    const box = document.getElementById('chatHistory');
    box.innerHTML = '<div class="chat-history-label">היסטוריה</div>' +
      '<div class="chat-history-empty">ההיסטוריה לא זמינה כרגע</div>';
  }
}
async function selectChat(el, sessionId) {
  document.querySelectorAll('.chat-item').forEach(b => b.classList.remove('active'));
  if (el) el.classList.add('active');
  if (isMobile()) toggleSidebar(false);
  if (!sessionId) return;
  try {
    const data = await apiGet('/api/session?agent=' + encodeURIComponent(AppState.agent) +
                              '&session=' + encodeURIComponent(sessionId));
    /* עוברים session רק אחרי טעינה מוצלחת, לא על שיחה שנכשלה */
    AppState.session = sessionId;
    resetModelContext('conversation');
    const c = document.getElementById('messagesContainer');
    c.innerHTML = '';
    (data.messages || []).forEach(m => {
      if (m.role === 'user') addUserMessage(m.content);
      else if (m.role === 'assistant') addAgentMessage(m.content);
    });
    if (!c.children.length) c.innerHTML = '<div class="empty-chat">שיחה ריקה.</div>';
  } catch (e) { showToast('טעינת השיחה נכשלה'); loadHistory(); }
}

/* לחיצה ארוכה על שיחה: שינוי שם או מחיקה, שניהם על הדיסק */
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
  document.getElementById('renameChatInput').value = session.title || '';
  document.getElementById('deleteBackdrop').classList.remove('hidden');
  document.getElementById('deleteSheet').classList.remove('hidden');
}
async function confirmRenameChat() {
  if (!pendingDelete) return;
  const session = pendingDelete;
  const title = document.getElementById('renameChatInput').value.trim();
  closeDeleteConfirm();
  try {
    const data = await apiPost('/api/session/rename',
      {agent: AppState.agent, session: session.id, title});
    if (data.renamed) {
      showToast(title ? 'שם השיחה עודכן' : 'השם אופס לכותרת המקורית');
      loadHistory();
    } else {
      showToast('שינוי השם נכשל: ' + (data.error || 'שגיאה'));
    }
  } catch (e) { showToast('שינוי השם נכשל, החיבור לשרת נכשל'); }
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

/* סיכום שיחה לזיכרון: המוח מציע, המשתמש מאשר. שום דבר לא נכתב
   ל-memory.md לפני האישור, והטקסט ניתן לעריכה לפני שמירה. */
let pendingMemory = null;
async function proposeMemory() {
  if (!pendingDelete) return;
  const session = pendingDelete;
  closeDeleteConfirm();
  showToast('מסכם את השיחה לזיכרון…');
  try {
    const data = await apiPost('/api/memory/propose',
      {agent: AppState.agent, session: session.id});
    if (!data.proposal) {
      showToast('הסיכום נכשל: ' + (data.error || 'שגיאה')); return;
    }
    pendingMemory = session;
    document.getElementById('memoryProposalInput').value = data.proposal;
    document.getElementById('memoryBackdrop').classList.remove('hidden');
    document.getElementById('memorySheet').classList.remove('hidden');
  } catch (e) { showToast('הסיכום נכשל, החיבור לשרת נכשל'); }
}
function closeMemoryProposal() {
  pendingMemory = null;
  document.getElementById('memoryBackdrop').classList.add('hidden');
  document.getElementById('memorySheet').classList.add('hidden');
}
async function approveMemory() {
  if (!pendingMemory) return;
  const session = pendingMemory;
  const proposal = document.getElementById('memoryProposalInput').value.trim();
  if (!proposal) { showToast('אין טקסט לאשר'); return; }
  closeMemoryProposal();
  try {
    const data = await apiPost('/api/memory/approve',
      {agent: AppState.agent, session: session.id, proposal});
    showToast(data.written ? 'נשמר בזיכרון האג׳נט'
                           : 'השמירה נכשלה: ' + (data.error || 'שגיאה'));
  } catch (e) { showToast('השמירה נכשלה, החיבור לשרת נכשל'); }
}
