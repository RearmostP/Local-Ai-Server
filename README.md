# Private AI Server

מערכת AI ביתית פרטית, לא להפצה. נבנית מחדש כפרויקט, נבדקת על השרת הנוכחי, ותעבור ל-NVMe החדש.

## מבנה

- `control/` — מנהל ראשי, מעביר חבילות בלבד בין תהליכים, עם זהות לכל תהליך ולכל בקשה.
- `model-manager/` — מנהל מודלים אחד: מנועי הרצה (Basalt, Ollama; ComfyUI נמחק, ייבנה על דיסק חדש, ראה IMAGE-MODELS.md) ומודלים, הדלקה, כיבוי, פינוי VRAM.
- `agents/` — ניהול אג'נטים: יצירה, אישיות, כלים, זיכרון, שיחות. מדברים עם מודל שפה רק דרך אג'נט.
- `tools/` — ארגז כלים: חיפוש אינטרנט, פתיחת אתרים, חילוץ קבצים. נגיש לכל מודל דרך האג'נט.
- `shared/` — קוד משותף אחד: `central_config.py` שכל שירות טוען דרך shim דק ב-`src/central_config.py`. אין עותקים.
- `web/` — ממשק אתר. מוניטור מצב החומרה הוא פונקציה פרטית של הממשק, בלי תהליך משלו. אין אפליקציות אנדרואיד כרגע.

## עקרונות

- הגדרות מרכזיות בשלושה קבצים ב-`config/`: `system.json` (פורטים, נתיבים, אג'נטים, כלים), `engines.json` (Basalt/Ollama: כתובת, פקודות, מודלים), `secrets.json` (טוקנים, 600, לא בגיטהב). אין נתיבים קשיחים בקוד.
- כל אג'נט אישיות נפרדת בתיקייה משלו: `workspace/agents/<id>/` עם `personality.md`, `memory.md` (מאושר בלבד), `conversations/<session>/` ארגז חול סגור (`chat.jsonl`, `attachments/`, `files/`), ו־`workspace/` משלו. מחיקת שיחה מוחקת את כל הארגז. לוגים לפי בעלים.
- למערכת יהיה משתמש ייעודי משלה. כרגע הכול ב-`/srv/ai`, במבנה הנכון משתמש נפרד.
- Root הוא מתג בשיחה, לא אג'נט נפרד. מאחורי הקלעים טוקן, לא משתמש root.
- שרת פרטי: לא שומרים עליו מתפקד בכל מחיר במהלך בנייה.

## התקנה

על הדיסק החדש, מתוך הריפו:

```bash
sudo ./install.sh
```

הסקריפט יוצר משתמש ייעודי `private-ai`, מתקין תחת הבית שלו,
כותב יחידות systemd לשירותים ומפעיל אותן, כך שהם חוזרים לבד
אחרי אתחול. הרצה חוזרת בטוחה: קונפיג, טוקנים ונתונים נשמרים.
`./install.sh --dry-run` מראה מה יקרה בלי לשנות כלום,
`--uninstall` מסיר יחידות ושומר נתונים.

במהלך ההתקנה יש שלב שמבקש מפתח Tailscale auth key, בקלט מוסתר
(לא מוצג על המסך ולא נדפס ללוג). Enter מדלג, `--skip-tailscale-key`
מדלג בלי לשאול, ובהתקנה לא־אינטראקטיבית מעבירים את המפתח במשתנה
סביבה: `TAILSCALE_AUTH_KEY=tskey-auth-... sudo -E ./install.sh`.
המפתח נשמר ב-`config/secrets.json` תחת `tailscale_auth_key`
בהרשאות 600. אם כבר יש מפתח שמור, הרצה חוזרת לא שואלת שוב.

מבנה תחת `~/ai-system/` של המשתמש הייעודי:

```
~/ai-system/
  services/    model-manager, agents, tools, web, shared/ (קוד בלבד)
  workspace/   agents/<id>/ personality.md, memory.md,
               conversations/<session>/, workspace/
  data/        checkpoints/
  logs/        לפי בעלים: model-manager agents tools web engines
  config/      system.json, engines.json, secrets.json (600)
  engines/     basalt/, ollama/ (בינאריים מורדים)
  models/      basalt/, ollama/ (משקלים, לא בגיטהב)
```

הסקריפט מוריד מנועים לתיקיית `engines/` (Basalt v0.11.0 מקובעת,
Ollama רשמי; `--no-engines` לדלג) וממלא פקודות ב-`engines.json`.
מוחות/מודלים ידני בלבד: לשים משקלים ב-`models/`, Basalt מצפה
ל-`models/basalt/model.basalt`. Tailscale לא מותקן מערכתית: שירות tailnet מקומי דרך RoleForge
(`pip install roleforge-core` ב-venv, import roleforge), tsnet עם
HTTPS MagicDNS לממשק. ה-auth key נמסר בשלב ההתקנה שלמעלה;
נשאר ידני פעם אחת רק הפעלת HTTPS certificates ב-Tailscale admin.
