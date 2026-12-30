# web API

הדפדפן מדבר רק עם שירות ה-web, אותו מקור, בלי CORS. שיחה הולכת לאג'נט, אף פעם לא ישירות למוח.

## נקודות קצה

- `GET /` ו-`GET /index.html` — הממשק הסופי, רקע #0c0c0c. רק index בשורש.
- `GET /css/*`, `GET /js/*` — קבצי ממשק. רק סיומות ברשימה לבנה
  (html/css/js/svg/png/ico/woff2), נתיב אמיתי (realpath) חייב להישאר
  בתוך תת־התיקייה. `config.json`, `src/`, מסמכים, גיבויים (`.bak`)
  ודפים ישנים בשורש לא מוגשים, גם לא דרך `..`.
- `GET /api/agents` — רשימת אג'נטים משירות האג'נטים.
- `GET /api/sessions?agent=...` — היסטוריית שיחות של אג'נט.
- `GET /api/session?agent=...&session=...` — הודעות של שיחה אחת.
- `POST /api/session/delete` עם `{"agent": "...", "session": "..."}`.
- `POST /api/chat` עם `{"agent": "adam", "session": "web-...", "text": "...", "root": false, "attachment": null}` — תשובת אג'נט.
  timeout פרוקסי `chat_proxy_timeout_seconds` (ברירת מחדל 960, מינימום
  930) — מעל תקרת התור של האג'נטים (900), כדי שתור ארוך לא יחזיר
  504 בזמן שהאג'נט ממשיך. צ'אט שני לאותו אג'נט+שיחה בזמן שהראשון
  מעובד נדחה ב־409 במקום להכפיל עיבוד.
- `GET /api/memory` — סריקת זיכרון ממנהל המודלים, RAM ו-VRAM אמיתיים.
- `GET /api/status` — מצב מנועים ממנהל המודלים.
- `POST /api/engine/start` עם `{"engine": "...", "model": "..."}`
  (timeout פרוקסי `engine_start_timeout_seconds`, ברירת מחדל 1800,
  מינימום 1080 — מעל המקרה הגרוע של מנהל המודלים: המתנה בתור
  לטעינת Ollama של 600, לולאת הדלקה של 360 עם טעינת 600 בתוכה,
  ועצירות מנוע. הממשק גם עוקב אחרי `/api/status`, ו־
  `AppState.engineBusy` חוסם לחיצה כפולה ופריקה בזמן הדלקה).
- `POST /api/engine/stop` עם `{"engine": "..."}`.

## אימות וטוקנים

- כל `POST /api/*` דורש `Content-Type: application/json` וגם
  `X-CSRF-Token` תקין, אחרת 403. הטוקן מוזרק ל-`index.html`
  באותו מקור (placeholder `__CSRF_TOKEN__`) ו-`js/api.js` שולח אותו.
  POST פשוט מדף זדוני לא יכול לקבוע את הכותרת, אז CSRF חסום.
- גוף בקשה מעל 5MB נדחה ב-413; `Content-Length` לא תקין ב-400.
- הפרוקסי מוסיף `X-Internal-Token` לכל קריאה לאג'נטים ולמנהל המודלים.
- הדפדפן שולח רק `root: true/false`. הפרוקסי מוסיף `X-Root-Token`
  לאג'נטים רק כש-`root` אמת וה-CSRF תקין. טוקני internal/root
  לעולם לא נשלחים לדפדפן.
- שגיאת upstream מחזירה לדפדפן הודעה גנרית בלבד (`upstream
  unavailable` ב־502, `upstream timeout` ב־504); פרטי השגיאה,
  כולל כתובת פנימית, נרשמים רק בלוג השרת.
- קבצי סוד ב-`config.json`: `internal_token_file` (ברירת מחדל
  `../.internal-token`), `root_token_file` (`../.root-token`),
  `csrf_token_file` (`../.csrf-token`), יחסית לתיקיית השירות.
  קובץ חסר/ריק = נכשל סגור: POST נדחה וטוקן לא נשלח במעלה הזרם.
  טוקן ה־CSRF נקרא מחדש מהקובץ בכל בקשה (הזרקה ל־index ואימות
  POST), אז החלפה/מחיקה שלו תקפה בלי אתחול; הדפדפן קולט את החדש
  בריענון עמוד. טוקני internal/root נקראים בעליית השירות.

פורטים וכתובות ב-`config.json`. ברירת מחדל: web על 18112, אג'נטים 18111, מנהל מודלים 18110.

## ממשק סופי מחובר, 2026-12-30

index.html + css/ + js/ מחוברים: שיחה, צירוף קובץ/תמונה, Markdown,
מתג Root, היסטוריה מ-/api/sessions ו-/api/session, חומרה מ-/api/memory,
מנועים מ-/api/status ו-/api/engine/start|stop, בחירת אג'נט בהגדרות.
תפעול שרת (הדלקה/שינה/ריבוט/כיבוי) עדיין מוק ויזואלי.
