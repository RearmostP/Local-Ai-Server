# tools

מחזור חיים: עולה עם המערכת, נופל וקם לבד, מדווח מצב למנהל הראשי.

לפני הפעלה ראשונה על שרת: ליצור את קובץ `config/secrets.json` עם הטוקנים (internal/root/csrf), הרשאות 600, לא בגיטהב. בלי קובץ טוקן פנימי השירות דוחה כל בקשה ב־503 (fail closed) ולא יוצר טוקן בעצמו; בלי קובץ טוקן root, כל `root: true` נדחה ונרשם. החלפת קובץ מסובבת טוקן בלי restart. טוקן ה־root שייך לשרשרת web→agents שמעבירה את מתג ה־root של המשתמש; שירות הכלים רק מאמת.

שירות אחד נותן את כל הכלים, בדפוס ננובוט: רשימה מרכזית, כל כלי עם שם, תיאור, פרמטרים ופונקציית ביצוע. האג'נט מבקש, השירות בודק הרשאות ומבצע, וכל באג נמצא בלוג אחד. כלי אינטרנט שייכים לארגז הכלים ונגישים לכל מוח, לא למודל ספציפי.

קוד ב־src, קובץ לכל נושא: central_config (שים שטוען את `shared/central_config.py`), config, tokens, permissions, registry, files, shell, web, server. הגדרות ב-`config/system.json` (חלק tools): פורט, allowed_dirs, רמות כלים (whitelist סגור always/allowed_dir/root/disabled, נבדק בטעינה ובעלייה — טעות הקלדה עוצרת את השירות במקום לפתוח כלי; disabled מכבה כלי גם עם root), מגבלות (תקרת פלט exec, תקרת edit ומגבלות web), ו־exec_sandbox/exec_unsandboxed_ack (ראו API.md). לוג ב-`logs/tools/`, טוקנים ב-`config/secrets.json`.

כרגע רץ ידנית בניסוי ב־/home/muse/new-system/tools, לא systemd, ולא יחזור לבד אחרי אתחול.

עדכון 2026-12-30 סבב 3 (tools): רשימת הקבצים למעלה כוללת את שים ה־central_config. `exec_sandbox: false` בלי `exec_unsandboxed_ack: true` מסרב ל־exec בלי root ומדפיס אזהרה בעלייה; עם ה־ack יש אזהרה בעלייה ובכל קריאה. פרטי שאר התיקונים (CRLF ב־edit, יצירת תיקיות בלי לעקוב אחרי symlink, שגיאות web_search, רמת disabled, מטמונים ותקרת threads) ב־API.md, סעיף סבב 3.

עדכון 2026-12-30 סבב תיקוני סקירת Code Review: אכיפת
פרופיל כלים פר־אג'נט כאן בשירות — `readonly` (Code Review)
הוא רק `read_file`/`list_dir`, כתיבה/עריכה/הרצה/אינטרנט
נדחים גם עם root, ו־`read_scope: system` נותן קריאה בכל עץ
המערכת חוץ מנתיבים רגישים (סודות/טוקנים, לוגים, נתוני
ריצה, שיחות/זיכרון/workspace של אג'נטים אחרים), בלי Root זמני. פרופיל לא
מוכר נכשל סגור. פרטים ב־API.md.
