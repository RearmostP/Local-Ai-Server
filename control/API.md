# מנהל ראשי (control) — קלט ופלט

בסיס: `http://<שרת>:11436`. כל התשובות JSON עם CORS פתוח (`Access-Control-Allow-Origin: *`), חוץ מקבצי תמונה.

## פרוטוקול חבילות — `POST /packet`

זה הערוץ בין תהליכים. מבנה חבילה קבוע:

```json
{
  "from": "app",
  "request_id": "abc123",
  "to": "image",
  "type": "generate",
  "payload": { "prompt": "חתול על ספה, אנימה" }
}
```

| שדה | חובה | משמעות |
|---|---|---|
| `from` | כן | זהות שולח רשומה ב-registry: `manager`, `image`, `llm`, `panel`, `tools`, `app`, `gallery`, `agent` |
| `request_id` | כן | זהות בקשה, חוזרת בתשובה כמו שהיא |
| `to` | כן | זהות יעד עם כתובת מקומית, או `manager` ל-ping בלבד |
| `type` | כן בפועל | סוג הבקשה, למשל `ping`, `status`, `generate`, `chat`, `extract` |
| `payload` | לא | תוכן הבקשה, המנהל לא נוגע בו |

תשובת הצלחה היא תשובת המתווך כמו שהיא:

```json
{ "from": "image", "request_id": "abc123", "ok": true, "payload": { } }
```

דחיות:

| מצב | קוד | פלט |
|---|---|---|
| חסר `from`/`request_id`/`to` | 400 | `{"ok": false, "error": "missing identity: from/request_id/to required"}` |
| שולח לא רשום | 403 | `{"ok": false, "error": "unknown process identity: <שם>"}` |
| יעד לא קיים או חיצוני | 404 | `{"ok": false, "error": "unknown or external target: <שם>"}` |
| יעד לא עונה | 502 | `{"from": "manager", "request_id": "...", "ok": false, "error": "target <שם> unreachable: ..."}` |
| `to: "manager"` עם type שאינו ping | 400 | `{"ok": false, "error": "manager only routes packets"}` |

כל דחייה מהסוגים הראשונים נרשמת ל-`logs/rejected.log`.

## נקודות נוספות

### `GET /health`
פלט: `{"process": "manager", "alive": true}`

### `GET /processes`
שולח ping לכל תהליך ומחזיר מצב. דוגמה מקוצרת:

```json
{
  "image": { "process": "image", "alive": true, "loaded": false, "models": ["wai-illustrious"] },
  "app": { "external": true, "note": "אפליקציית אנדרואיד, לקוח חיצוני" },
  "gallery": { "external": true, "note": "שרת גלריה במרכז המחשוב 100.64.193.97:8767, עובד כמו שהוא" }
}
```

### `GET /v1/models`
רשימת מודלים בסגנון OpenAI: תמיד `image-model`, ועוד מודלי השפה מ-`llm` אם הוא עונה.

```json
{ "object": "list", "data": [ { "id": "image-model", "object": "model", "owned_by": "local" } ] }
```

### `POST /v1/chat/completions`
קלט בסגנון OpenAI. אם `model` הוא `image-model` — ההודעה האחרונה של המשתמש נשלחת כחבילת `generate` ל-image (עם תמונת רפרנס אם צורפה כ-`image_url`, ועם `remember_previous: true`). כל מודל אחר — חבילת `chat` ל-llm.

```json
{ "model": "qwen4-local:32k", "messages": [ { "role": "user", "content": "שלום" } ], "stream": false }
```

פלט: `chat.completion` רגיל עם `choices[0].message.content`. לתמונה, התוכן הוא הסבר בעברית + קישור Markdown לתמונה. עם `stream: true` מוחזר SSE, אבל שימו לב: זה לא סטרימינג אמיתי — כל התשובה מגיעה ב-chunk אחד בסוף, ואז `[DONE]`.

### `POST /jobs/image`
קלט: `prompt`, ובאופן אופציונלי `negative_prompt`, `reference_image` (base64 או data URL), `denoise` (ברירת מחדל 0.65), `force_model`, `remember_previous` (ברירת מחדל true).
פלט מיידי, קוד 202: `{"job_id": "a1b2c3d4e5f6", "status": "queued"}`

### `GET /jobs/<id>`
פלט: המשימה עם `status` אחד מ-`queued`/`running`/`done`/`error`. ב-`done` עם תמונה נוספים `image_url`, `filename`, `reason_he`, `model_name`, `seconds`, ו-`text` מוכן להצגה בצ'אט. לא נמצא — 404.

### `GET /images` · `GET /images/<name>` · `DELETE /images/<name>`
רשימת PNG בתיקיית הפלט, הורדת קובץ, ומחיקת PNG. שם הקובץ מנוקה ל-basename בלבד.

### `POST /extract`
מועבר כחבילת `extract` ל-tools בזהות `app`. קלט ופלט כמו ב-tools/API.md.

### `POST /agent/sessions` · `GET /agent/sessions` · `DELETE /agent/sessions/<chat_id>` · `POST /agent/sessions/sync`
מועבר כחבילות `session_create`/`session_list`/`session_delete` ל-agent בזהות `app`.
צ'אט חדש באפליקציה יוצר session, מחיקת צ'אט מוחקת את זיכרונו בשרת,
ו-sync יוצר sessions לצ'אטים קיימים ומבצע מחיקות ממתינות. פירוט ב-services/agent/API.md.

### `GET /agent/personalities` · `POST /agent/personality`
רשימת אישיות האג'נט (ברירת מחדל אדם) וקביעת ברירת המחדל עם
`{"personality": "adam"}`. לצ'אט מסוים אפשר לשלוח `personality`
ביצירת session או בגוף צ'אט.

ב-`POST /v1/chat/completions`, גוף עם `chat_id`/`session_id`/`user` או מודל
`agent-local` מנותב לאג'נט (session, זיכרון, כלים) במקום ישירות ל-llm.
`GET /v1/models` כולל גם `agent-local`.

`GET /v1/models` כולל תמיד גם `qwen4-local:256k` (וירטואלי, ראה
services/llm/API.md), גם כש-Ollama כבוי, כדי שיהיה ניתן לבחירה
באפליקציה; צ'אט איתו מפעיל את Ollama דרך האג'נט/llm עם
`num_ctx=262144`. ברירת המחדל נשארת `qwen4-local:32k`.
