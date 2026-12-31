/* קריאות API לשירות ה-web, אותו מקור, בלי CORS.
   POST שולח X-CSRF-Token שהשרת הזריק ל-index.html; בלי זה השרת מחזיר 403.
   טוקני internal/root לעולם לא מגיעים לדפדפן — ה-web מוסיף אותם בפרוקסי.
   apiGet זורק על סטטוס שגיאה (502/504 מהפרוקסי וכו'): הקורא חייב
   לטפל ב-catch ולא להציג "מחובר" או נתונים ישנים על כשל. */
function csrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.content : '';
}
async function apiGet(path, options) {
  /* timeoutMs אופציונלי: מוניטור חומרה לא מחכה לנצח למדידה תקועה */
  let signal = options && options.signal;
  if (!signal && options && options.timeoutMs) {
    const controller = new AbortController();
    setTimeout(() => controller.abort(), options.timeoutMs);
    signal = controller.signal;
  }
  const res = await fetch(path, {signal});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || ('HTTP ' + res.status));
    err.status = res.status;
    throw err;
  }
  return data;
}
async function apiPost(path, body, options) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': csrfToken(),
    },
    body: JSON.stringify(body || {}),
    signal: options && options.signal,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.error) data.error = 'HTTP ' + res.status;
  return data;
}
/* POST עם תשובת SSE: onEvent נקרא לכל אירוע כשהוא מגיע,
   כך המילים מופיעות במסך תוך כדי שהמוח מייצר אותן.
   מחזיר את אירוע ה-done האחרון, או null אם הזרם נסגר בלעדיו. */
async function apiPostStream(path, body, options) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': csrfToken(),
      'Accept': 'text/event-stream',
    },
    body: JSON.stringify(body || {}),
    signal: options && options.signal,
  });
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => ({}));
    return {type: 'done', result: {error: data.error || ('HTTP ' + res.status)}};
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let last = null;
  const handleBlock = block => {
    for (const line of block.split('\n')) {
      const trimmed = line.trim();
      if (!trimmed.startsWith('data:')) continue;
      const data = trimmed.slice(5).trim();
      if (!data) continue;
      let event;
      try { event = JSON.parse(data); } catch (e) { continue; }
      if (event.type === 'done') last = event;
      if (options && options.onEvent) options.onEvent(event);
    }
  };
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, {stream: true});
    let split;
    while ((split = buffer.indexOf('\n\n')) >= 0) {
      handleBlock(buffer.slice(0, split));
      buffer = buffer.slice(split + 2);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) handleBlock(buffer);
  return last;
}
