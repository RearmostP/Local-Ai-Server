/* מנועים ומודלים: מצב, הדלקה, פריקה, פריקת חירום.
   משתמש ב-refreshSettings וב-polling המשותף מ-js/settings.js,
   וב-fmtFreed מ-js/util.js. נטען אחרי settings.js. */
/* שם מודל קצר לתצוגה: בלי רג'יסטרי/ארגון, בלי תג קוונטיזציה
   ובלי סיומות אריזה. השם המלא נשאר ב-title ובלחיצה ארוכה.
   Qwen4-35B-A3B-Uncensored-STQ-3.000bpw-16GB -> Qwen4-35B-A3B
   hf.co/unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF:Q3_K_M
     -> Qwen3-Coder-30B-A3B */
function shortModelName(name) {
  if (!name) return '';
  let base = String(name).split('/').pop().split(':')[0];
  const drop = /^(uncensored|instruct|chat|gguf|stq|awq|gptq|f16|bf16|fp16|q\d.*|\d+(\.\d+)?bpw|\d+gb)$/i;
  const parts = base.split('-');
  while (parts.length > 1 && drop.test(parts[parts.length - 1])) {
    parts.pop();
  }
  base = parts.join('-');
  if (base.length > 30) {
    const kept = [];
    for (const part of base.split('-')) {
      if (kept.join('-').length + part.length + 1 > 30) break;
      kept.push(part);
    }
    base = (kept.length ? kept.join('-') : base.slice(0, 30)) + '…';
  }
  return base;
}
function attachModelNameLongPress(el, fullName) {
  /* לחיצה ארוכה מציגה את השם המלא בטוסט; title עושה אותו
     דבר בעכבר. האלמנט של המודל הפעיל נשאר בין רינדורים, אז
     קושרים פעם אחת ומעדכנים רק את השם השמור. */
  el.title = fullName || '';
  el.dataset.fullName = fullName || '';
  if (el.dataset.longPressBound) return;
  el.dataset.longPressBound = '1';
  let timer = null, startX = 0, startY = 0;
  const cancel = () => clearTimeout(timer);
  el.addEventListener('pointerdown', e => {
    startX = e.clientX; startY = e.clientY;
    timer = setTimeout(() => {
      if (navigator.vibrate) navigator.vibrate(30);
      if (el.dataset.fullName) showToast(el.dataset.fullName);
    }, 550);
  });
  el.addEventListener('pointermove', e => {
    if (Math.abs(e.clientX - startX) > 10 ||
        Math.abs(e.clientY - startY) > 10) cancel();
  });
  el.addEventListener('pointerup', cancel);
  el.addEventListener('pointercancel', cancel);
  el.addEventListener('pointerleave', cancel);
  el.addEventListener('contextmenu', e => e.preventDefault());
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
  const loadedName = basaltLoaded ? (basalt.model || 'Basalt') :
    ollamaLoaded ? (ollama.model || 'Ollama') : '';
  setText('activeModelName',
    loadingId ? ('טוען את ' + (loadingId === 'basalt' ? 'Basalt' : 'Ollama') + '...') :
    loadedName ? shortModelName(loadedName) : 'אין מודל טעון כרגע');
  const activeNameEl = document.getElementById('activeModelName');
  if (activeNameEl) attachModelNameLongPress(activeNameEl, loadedName);
  /* Unload פעיל רק כשמודל טעון באמת; אחרת מושבת, לא טוסט */
  const unloadBtn = document.getElementById('unloadBtn');
  if (unloadBtn) {
    const canUnload = (basaltLoaded || ollamaLoaded) &&
      !AppState.engineBusy;
    unloadBtn.disabled = !canUnload;
    unloadBtn.title = canUnload ? 'פרוק מודל מה-VRAM' :
      (AppState.engineBusy ? 'פעולת מנוע כבר רצה' : 'אין מודל טעון');
  }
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
    title.textContent = shortModelName(name) + ' · ' + label;
    attachModelNameLongPress(title, name);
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
     עוקבים אחרי /api/status תוך כדי דרך ה-polling המשותף
     (סיבת 'engine', בלי טיימר שני מעל מוניטור החומרה), ובסוף
     בודקים סטטוס אמיתי לפני שמציגים שגיאה — המנוע יכול לעלות
     גם אם ה-POST נכשל. */
  startSettingsPolling('engine');
  let data;
  try {
    data = await apiPost('/api/engine/start', {engine, model});
    resetModelContext('engine');
  } catch (e) {
    data = {error: 'החיבור לשרת נכשל'};
  } finally {
    stopSettingsPolling('engine');
  }
  try {
    const refreshed = await refreshSettings();
    const state = engineState(engine);
    if (!refreshed) {
      return {ok: false, state,
              error: data.error || 'לא הצלחתי לאמת את מצב המנוע'};
    }
    if (state === 'loaded' || state === 'loading') {
      const e = AppState.engines[engine] || {};
      return {ok: true, state, model: e.model || model};
    }
    return {ok: false, state, error: data.error || 'המנוע לא עלה'};
  } finally {
    AppState.engineBusy = false;
    renderEngines();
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
  /* פורקים רק מודל שטעון באמת ב-VRAM. מנוע שרק דלוק (up) בלי
     מודל אינו "נפרק", והטוסט לא טוען שמשהו שוחרר. */
  const active = basalt.state === 'loaded' ? 'basalt' :
    (ollama.state === 'loaded' ? 'ollama' : null);
  if (!active) { showToast('אין מודל טעון כרגע'); return; }
  AppState.engineBusy = true;
  renderEngines();
  try {
    showToast('פורק את ' + active + '...');
    const data = await apiPost('/api/engine/stop', {engine: active});
    resetModelContext('engine');
    if (data.error) {
      showToast('שגיאה: ' + data.error);
      await refreshSettings();
      return;
    }
    const refreshed = await refreshSettings();
    if (!refreshed) {
      showToast('נשלחה פריקה, אבל לא הצלחתי לאמת את המצב');
    } else if (engineState(active) === 'loaded') {
      showToast('המודל עדיין טעון, הפריקה לא הושלמה');
    } else {
      showToast('המודל נפרק מה-VRAM');
    }
  } catch (e) {
    showToast('שגיאה: החיבור לשרת נכשל');
  } finally {
    AppState.engineBusy = false;
    renderEngines();
  }
}
function openEmergencyConfirm() {
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  document.getElementById('emergencyBackdrop').classList.remove('hidden');
  document.getElementById('emergencySheet').classList.remove('hidden');
}
function closeEmergencyConfirm() {
  document.getElementById('emergencyBackdrop').classList.add('hidden');
  document.getElementById('emergencySheet').classList.add('hidden');
}
async function confirmEmergencyUnload() {
  closeEmergencyConfirm();
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  AppState.engineBusy = true;
  const btn = document.getElementById('emergencyBtn');
  if (btn) { btn.disabled = true; btn.textContent = 'פורק...'; }
  showToast('פריקת חירום: מוריד הכול מהזיכרון...');
  try {
    const data = await apiPost('/api/engine/emergency-unload', {});
    resetModelContext('engine');
    await refreshSettings();
    if (data.ok) {
      const freed = data.freed || {};
      showToast('הכול נפרק · שוחרר VRAM ' + fmtFreed(freed.vram_mib) +
        ' · RAM ' + fmtFreed(freed.ram_mib));
    } else {
      showToast('שגיאה: ' + (data.error || 'הפריקה לא הושלמה'));
    }
  } catch (e) {
    showToast('שגיאה: החיבור לשרת נכשל');
  } finally {
    AppState.engineBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = 'פריקת חירום'; }
    renderEngines();
  }
}
async function loadModel(engine, name) {
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  showToast('טוען את ' + shortModelName(name) + '...');
  const result = await startEngine(engine, name);
  showToast(result.ok
    ? (result.state === 'loading' ? ('טוען את ' + shortModelName(name) + '...') : ('נטען: ' + shortModelName(result.model || name)))
    : ('שגיאה: ' + result.error));
}
