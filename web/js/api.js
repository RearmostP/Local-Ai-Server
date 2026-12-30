/* קריאות API לשירות ה-web, אותו מקור, בלי CORS.
   POST שולח X-CSRF-Token שהשרת הזריק ל-index.html; בלי זה השרת מחזיר 403.
   טוקני internal/root לעולם לא מגיעים לדפדפן — ה-web מוסיף אותם בפרוקסי.
   apiGet זורק על סטטוס שגיאה (502/504 מהפרוקסי וכו'): הקורא חייב
   לטפל ב-catch ולא להציג "מחובר" או נתונים ישנים על כשל. */
function csrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.content : '';
}
async function apiGet(path) {
  const res = await fetch(path);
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
