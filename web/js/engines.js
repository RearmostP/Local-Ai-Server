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
  let base = String(name).split('/').pop().split(':')[0]
    .replace(/\.(gguf|ggml|safetensors|bin|basalt)$/i, '');
  /* סימוני קוונטיזציה/אריזה בסוף השם: FP8, FP4, INT4/8, NF4,
     MXFP4, NVFP4, E4M3/E5M2, W8A8, Q4_K_M, IQ3, 4bit, AWQ... */
  const drop = /^(uncensored|instruct|chat|gguf|ggml|safetensors|stq|awq|gptq|exl2|mlx|bnb|quant|quantized|f16|f32|bf16|fp16|fp32|fp8|fp4|int8|int4|int2|nf4|nf8|mxfp4|mxfp8|nvfp4|e4m3(fn)?|e5m2(fn)?|w\d+a\d+|q\d.*|iq\d.*|\d+(\.\d+)?bpw|\d+gb|\d+bit)$/i;
  const parts = base.split('-');
  while (parts.length) {
    const last = parts[parts.length - 1];
    if (parts.length > 1 && drop.test(last)) {
      parts.pop(); continue;
    }
    /* סיומת עם קו תחתון: Model_fp8, FP8_e4m3fn, Model_q4_k_m.
       מורידים מקטעי קוונטיזציה מהסוף; אם כל החלק כזה, כל
       החלק יורד. שם כמו t5xxl_fp8_e4m3fn נשאר t5xxl. */
    if (!last.includes('_')) break;
    const segments = last.split('_');
    let trimmed = false;
    while (segments.length > 1 &&
           drop.test(segments[segments.length - 1])) {
      segments.pop();
      trimmed = true;
    }
    if (!trimmed) break;
    if (segments.length === 1 && drop.test(segments[0])) {
      if (parts.length === 1) break; /* לא מרוקנים את השם */
      parts.pop();
    } else {
      parts[parts.length - 1] = segments.join('_');
      /* אחרי קיצוץ הקו התחתון החלק החדש אינו סיומת להסרה,
         אבל חלק שלפניו אולי כן (Model-FP8_e4m3fn כבר טופל;
         Model-Instruct_fp8 -> Model) */
      if (!drop.test(parts[parts.length - 1])) break;
    }
  }
  base = parts.join('-');
  if (base.length > 30) {
    /* מקסימום 30 תווים כולל ה-…: חלקים שלמים עד 29 תווים.
       החישוב הישן הוסיף מפריד גם לחלק הראשון ואפשר 30+… */
    const kept = [];
    for (const part of base.split('-')) {
      const candidate = kept.length ? kept.join('-') + '-' + part : part;
      if (candidate.length > 29) break;
      kept.push(part);
    }
    base = (kept.length ? kept.join('-') : base.slice(0, 29)) + '…';
  }
  return base;
}
function loadedModels(e) {
  /* כל המודלים התושבים של מנוע (Ollama יכול להחזיק כמה).
     שרת ישן בלי loaded_models: נופלים ל-model היחיד. */
  const list = (e && Array.isArray(e.loaded_models))
    ? e.loaded_models.filter(n => typeof n === 'string' && n)
    : [];
  if (list.length) return list;
  return (e && e.model) ? [e.model] : [];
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
  /* כל התושבים, לא רק הראשון: Ollama יכול להחזיק כמה מודלים */
  const loadedNames = basaltLoaded ? loadedModels(basalt) :
    ollamaLoaded ? loadedModels(ollama) : [];
  const loadedLabel = loadedNames.length
    ? loadedNames.map(shortModelName).join(' + ')
    : (basaltLoaded ? 'Basalt' : ollamaLoaded ? 'Ollama' : '');
  setText('activeModelLabel', loadedNames.length > 1
    ? 'מודלים טעונים כרגע ב-VRAM' : 'מודל טעון כרגע ב-VRAM');
  setText('activeModelName',
    loadingId ? ('טוען את ' + (loadingId === 'basalt' ? 'Basalt' : 'Ollama') + '...') :
    loadedLabel || 'אין מודל טעון כרגע');
  const activeNameEl = document.getElementById('activeModelName');
  if (activeNameEl) {
    attachModelNameLongPress(activeNameEl, loadedNames.join('\n'));
  }
  /* Unload פעיל רק כשמודל טעון באמת; אחרת מושבת, לא טוסט */
  const unloadBtn = document.getElementById('unloadBtn');
  if (unloadBtn) {
    const canUnload = (basaltLoaded || ollamaLoaded) &&
      !AppState.engineBusy;
    unloadBtn.disabled = !canUnload;
    /* Unload עוצר את המנוע כולו, אז כל התושבים יורדים יחד */
    unloadBtn.title = canUnload
      ? (loadedNames.length > 1
          ? 'פרוק את כל המודלים מה-VRAM (המנוע נשאר דלוק)'
          : 'פרוק מודל מה-VRAM (המנוע נשאר דלוק)')
      : (AppState.engineBusy ? 'פעולת מנוע כבר רצה' : 'אין מודל טעון');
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
  /* כל תושב מסומן Loaded, גם אם יש כמה; תושב שלא מופיע
     ברשימת הזמינים עדיין מוצג, שלא ייעלם מהתצוגה */
  const loaded = loadedModels(e);
  const names = [...(e.models || [])];
  loaded.forEach(name => {
    if (!names.includes(name)) names.push(name);
  });
  names.forEach(name => {
    const row = document.createElement('div');
    row.className = 'model-row';
    const title = document.createElement('div');
    title.className = 'model-name mono';
    title.textContent = shortModelName(name) + ' · ' + label;
    attachModelNameLongPress(title, name);
    const btn = document.createElement('button');
    btn.className = 'load-btn';
    const isLoaded = loaded.includes(name);
    btn.textContent = isLoaded ? 'Loaded' : 'Load';
    btn.disabled = isLoaded;
    btn.onclick = () => loadModel(id, name);
    row.appendChild(title);
    row.appendChild(btn);
    box.appendChild(row);
  });
  if (!box.children.length) {
    box.innerHTML = '<div class="model-row"><div class="model-name">אין מודלים זמינים ב־' + label + '</div></div>';
  }
}
async function startEngine(engine, model, expectLoaded) {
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
    /* הריענון שאחרי ה-POST רואה loading (שלנו או מפעולה
       אחרת): syncLoadingPolling כבר השאיר את המעקב רץ עד
       סטטוס בלי loading. אם הריענון נכשל אבל ה-POST עצמו
       אמר loading, גם אז ממשיכים לעקוב. */
    if (!refreshed && data.state === 'loading') {
      startSettingsPolling('loading');
    }
    if (!refreshed) {
      return {ok: false, state,
              error: data.error || 'לא הצלחתי לאמת את מצב המנוע'};
    }
    /* הדלקת מנוע בלבד מצליחה במצב on (דלוק, בלי מודל);
       טעינת מודל מצליחה רק ב-loaded. loading = עדיין בדרך. */
    if (state === 'loading' || state === 'loaded' ||
        (state === 'on' && !expectLoaded)) {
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
  const e = AppState.engines[id] || {};
  /* לחיצה על המנוע הפעיל מכבה אותו; לחיצה על מנוע כבוי
     מדליקה אותו בלבד, בלי לטעון מודל. מודל טוענים ידנית
     מכפתור Load ברשימה למטה. */
  if (engineRunning(e) && e.state !== 'loading' &&
      AppState.selectedEngine === id) {
    AppState.engineBusy = true;
    renderEngines();
    try {
      showToast('מכבה את ' + engine + '...');
      const data = await apiPost('/api/engine/stop', {engine: id});
      resetModelContext('engine');
      await refreshSettings();
      showToast(data.error ? ('שגיאה: ' + data.error)
        : (engine + ' כבוי'));
    } catch (err) {
      showToast('שגיאה: החיבור לשרת נכשל');
    } finally {
      AppState.engineBusy = false;
      renderEngines();
    }
    return;
  }
  AppState.selectedEngine = id;
  if (engineRunning(e)) { renderEngines(); return; }
  /* הדגשה לבנה עוברת מיד בלחיצה, עם מצב טוען */
  AppState.engines[id] = Object.assign({}, e, {state: 'loading', up: true});
  renderEngines();
  showToast('מדליק את ' + engine + '...');
  const result = await startEngine(id, null, false);
  showToast(result.ok
    ? (engine + ': ' + (result.state === 'loading' ? 'טוען...' :
        result.state === 'loaded' ? 'נטען' : 'דלוק, בלי מודל'))
    : ('שגיאה: ' + result.error));
}
async function unloadModel() {
  if (AppState.engineBusy) {
    showToast('פעולת מנוע כבר רצה, המתן לסיומה'); return;
  }
  const basalt = AppState.engines.basalt || {};
  const ollama = AppState.engines.ollama || {};
  /* Unload פורק רק את המודל מה-VRAM; המנוע נשאר דלוק במצב
     on ואפשר לטעון מודל שוב מהרשימה. כיבוי מנוע: לחיצה על
     כפתור המנוע הפעיל. */
  const active = basalt.state === 'loaded' ? 'basalt' :
    (ollama.state === 'loaded' ? 'ollama' : null);
  if (!active) { showToast('אין מודל טעון כרגע'); return; }
  const residentCount = loadedModels(
    active === 'basalt' ? basalt : ollama).length;
  AppState.engineBusy = true;
  renderEngines();
  try {
    showToast('פורק את המודל מ־' + active + '...');
    const data = await apiPost('/api/engine/unload', {engine: active});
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
      showToast(residentCount > 1
        ? 'עדיין יש מודלים טעונים, הפריקה לא הושלמה'
        : 'המודל עדיין טעון, הפריקה לא הושלמה');
    } else {
      showToast(residentCount > 1
        ? 'כל המודלים נפרקו, המנוע נשאר דלוק'
        : 'המודל נפרק, המנוע נשאר דלוק');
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
  const result = await startEngine(engine, name, true);
  showToast(result.ok
    ? (result.state === 'loading' ? ('טוען את ' + shortModelName(name) + '...') : ('נטען: ' + shortModelName(result.model || name)))
    : ('שגיאה: ' + result.error));
}
