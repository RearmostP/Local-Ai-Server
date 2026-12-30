/* קריאות API לשירות ה-web, אותו מקור, בלי CORS.
   POST שולח X-CSRF-Token שהשרת הזריק ל-index.html; בלי זה השרת מחזיר 403.
   טוקני internal/root לעולם לא מגיעים לדפדפן — ה-web מוסיף אותם בפרוקסי. */
function csrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.content : '';
}
async function apiGet(path) {
  const res = await fetch(path);
  return res.json().catch(() => ({}));
}
async function apiPost(path, body) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-CSRF-Token': csrfToken(),
    },
    body: JSON.stringify(body || {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.error) data.error = 'HTTP ' + res.status;
  return data;
}
