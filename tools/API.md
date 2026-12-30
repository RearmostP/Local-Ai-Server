# tools API

פורט 18113, מקומי בלבד (127.0.0.1).

## אימות

כל endpoint, כולל GET, דורש כותרת `X-Internal-Token` שמתאימה לקובץ הטוקן הפנימי (`internal_token_file` ב־config, ברירת מחדל `../.internal-token` יחסית לתיקיית השירות). קובץ חסר/ריק — fail closed, כל בקשה 503; טוקן שגוי או חסר — 401. הקובץ נקרא בכל בקשה, החלפתו מסובבת טוקן בלי restart. הקבצים על השרת בלבד, לא ב־git.

`root: true` בגוף הוא רק בקשה: הוא מתכבד רק אם גם כותרת `X-Root-Token` מתאימה לקובץ טוקן ה־root (`root_token_file`, ברירת מחדל `../.root-token`). אחרת כל הקריאה נדחית ב־403 ונרשמת בלוג כ־`root_denied`. מודל או תהליך מקומי לא יכולים לתת לעצמם root בכתיבת true ב־JSON.

POST דורש `Content-Type: application/json` (אחרת 415), גוף עד 10MB (אחרת 413), Content-Length תקין (אחרת 400).

- `GET /status` — כלים, תיקיות מורשות, רמות הרשאה.
- `GET /tools` — הגדרות כלים למוח, פורמט function של OpenAI.
- `POST /call` — `{"agent", "root", "tool", "arguments"}` מחזיר `{"ok": true, "result"}` או `{"ok": false, "error"}`.

כלים: read_file, write_file, edit_file, list_dir, exec, web_search, web_fetch. אין כלי מחיקה כרגע.

הרשאות נאכפות כאן, לא באג'נט. בלי root כל נתיב חייב להיפתר בתוך allowed_dirs אחרי פתרון `..` וקישורים סמליים. עם root (מאומת בטוקן), allowed_dirs לא חל. root הוא מתג בשיחה, לא משתמש root של מערכת ההפעלה. רמות ב־config: always, allowed_dir, root — כרגע exec הוא allowed_dir. תוצאות נחתכות ל־result_limit_chars. כל קריאה נרשמת ל־log_file: מי, כלי, root, `outcome` (approved / rejected / error / root_denied / unauthorized / unknown_tool), תקציר. שדה `approved` הישן נשמר ומשמעותו outcome=approved בלבד — שגיאת כלי לא נרשמת כמאושרת.

exec בלי root רץ בארגז חול bubblewrap: רק allowed_dirs כתיבה, מערכת קריאה בלבד, בלי /etc, בלי בית, בלי רשת. בדיקת תיקיית עבודה לבדה אינה גבול, כי cat מתעלם ממנה. עם root הפקודה רצה ישירות. פלט exec נקרא בזרם עד תקרה של `exec_output_limit_bytes` (ברירת מחדל 256KB ל־stdout+stderr יחד); פקודה שמציפה נהרגת בתקרה ומוחזר מה שנכנס עם הערה, וגם timeout הורג את קבוצת התהליכים ומחזיר פלט חלקי. הפלט לא צובר ב־RAM בלי גבול.

read_file קורא בזרם: מדלג offset שורות, לוקח limit (עד 2000), שורה ארוכה מ־64KB נחתכת. הקובץ לא נטען שלם לזיכרון, והכותרת אומרת אם יש עוד שורות במקום סך שלא נספר.

web_fetch ו־web_search פותרים DNS פעם אחת, דורשים שכל התשובות יהיו כתובות ציבוריות, ומתחברים ל־IP המאומת עצמו — אין resolution שני ש־DNS תוקף יכול לענות עליו אחרת (DNS rebinding). ב־HTTPS ה־SNI ואימות התעודה נשארים על שם המארח המקורי, וכותרת Host נושאת את השם המקורי, כך שאירוח וירטואלי ובדיקת תעודה מתנהגים רגיל; רק הכתובת המחויגת מעוגנת. כל redirect נפתר ומאומת מחדש. כתובות LAN/loopback/metadata ו־URL עם סיסמה נדחים.

עדכון 2026-12-30 סבב 2: `edit_file` מוגבל ל־`edit_max_bytes`
(ברירת מחדל 5MB) כי הוא קורא קובץ שלם; קובץ גדול נדחה עם
הסבר. פתיחת קובץ בלי root משתמשת ב־`O_NOFOLLOW` ובדיקת fd,
כך החלפת symlink אחרי בדיקת הנתיב לא מוציאה קריאה/כתיבה
מהתיקיות המותרות. בלוג, `agent` ו־`tool` נחתכים ל־100 תווים.

עדכון 2026-12-30 סקירה נקייה (tools): רמות כלים הן whitelist
סגור (`always` / `allowed_dir` / `root`) ונכשלות סגור — רמה חסרה
או שגיאת הקלדה כמו `roo` נדחית בקריאה, ה־config נבדק בטעינה,
והשירות לא עולה אם רמה מציינת כלי לא מוכר או לכלי מוכר אין
רמה (כדי לכבות כלי מגדירים לו `root`). שגיאות ללקוח גנריות: בלי
נתיבי שרת, בלי רשימת allowed_dirs ובלי URL פנימי; הפירוט המלא
נשאר בלוג השרת בלבד, והלקוח מקבל סוג כשל (לא נמצא, אין הרשאה,
timeout וכדומה) או הסבר בטוח שהכלי כתב במפורש. `edit_file`
פותח פעם אחת, קורא וכותב באותו fd תחת נעילה פר־נתיב, ובודק
לפני הכתיבה שהקובץ לא השתנה מאז הקריאה — שינוי חיצוני עוצר את
העריכה במקום להידרס. `list_dir` לא נופל על רשומה אחת פגומה:
symlink שבורה או קובץ שנמחק באמצע מוצגים כ־`unreadable` ושאר
הרשימה חוזרת כרגיל. מגבלות ה־web עברו ל־config:
`web_search_max_bytes`, `web_fetch_max_bytes`,
`web_timeout_seconds`, `web_max_redirects`,
`web_search_attempts`, `web_search_max_results` (הערכים הנוכחיים
הם אלה שהיו קשיחים בקוד). exec בארגז חול בלי allowed_dirs
נדחה מיד בהודעה ברורה שצריך להגדיר allowed_dirs או root, במקום
כשל מבלבל של bubblewrap. נתיבי בקשה מנורמלים לפני ההתאמה, אז
`/status?x=1`, `/status/` ו־`/call?x=1` עובדים כמו `/status`
ו־`/call`.
