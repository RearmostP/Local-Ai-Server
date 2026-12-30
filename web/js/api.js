/* קריאות API לשירות ה-web, אותו מקור, בלי CORS */
async function apiGet(path) {
  const res = await fetch(path);
  return res.json().catch(() => ({}));
}
async function apiPost(path, body) {
  const res = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body || {}),
  });
  return res.json().catch(() => ({}));
}
