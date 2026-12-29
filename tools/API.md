# tools API

פורט 18113, מקומי בלבד.

- `GET /status` — כלים, תיקיות מורשות, רמות הרשאה.
- `GET /tools` — הגדרות כלים למוח, פורמט function של OpenAI.
- `POST /call` — `{"agent", "root", "tool", "arguments"}` מחזיר `{"ok": true, "result"}` או `{"ok": false, "error"}`.

כלים: read_file, write_file, edit_file, list_dir, exec, web_search, web_fetch. אין כלי מחיקה כרגע.

הרשאות נאכפות כאן, לא באג'נט. בלי root כל נתיב חייב להיפתר בתוך allowed_dirs אחרי פתרון `..` וקישורים סמליים. עם root, allowed_dirs לא חל. root הוא מתג בשיחה, לא משתמש root של מערכת ההפעלה. רמות ב-config: always, allowed_dir, root. תוצאות נחתכות ל-result_limit_chars. כל קריאה נרשמת ל-log_file: מי, כלי, root, אושר או נדחה, תקציר.

exec בלי root רץ בארגז חול bubblewrap: רק allowed_dirs כתיבה, מערכת קריאה בלבד, בלי /etc, בלי בית, בלי רשת. בדיקת תיקיית עבודה לבדה אינה גבול, כי cat מתעלם ממנה. עם root הפקודה רצה ישירות.
