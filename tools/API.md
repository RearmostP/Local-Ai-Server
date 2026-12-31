# tools API

פורט 18113, מקומי בלבד (127.0.0.1).

## אימות

כל endpoint, כולל GET, דורש כותרת `X-Internal-Token` שמתאימה לטוקן הפנימי ב-`config/secrets.json`. קובץ חסר/ריק — fail closed, כל בקשה 503; טוקן שגוי או חסר — 401. הקובץ נבדק (stat) בכל בקשה ונקרא מחדש רק כשהשתנה, החלפת הערך מסובבת טוקן בלי restart. הקובץ על השרת בלבד, לא בגיטהב.

`root: true` בגוף הוא רק בקשה: הוא מתכבד רק אם גם כותרת `X-Root-Token` מתאימה לטוקן ה-root ב-`config/secrets.json`. אחרת כל הקריאה נדחית ב־403 ונרשמת בלוג כ־`root_denied`. מודל או תהליך מקומי לא יכולים לתת לעצמם root בכתיבת true ב־JSON.

POST דורש `Content-Type: application/json` (אחרת 415), גוף עד 10MB (אחרת 413), Content-Length תקין (אחרת 400).

- `GET /status` — כלים, תיקיות מורשות, רמות הרשאה.
- `GET /tools` — הגדרות כלים למוח, פורמט function של OpenAI.
- `POST /call` — `{"agent", "session", "root", "tool", "arguments"}` מחזיר `{"ok": true, "result"}` או `{"ok": false, "error"}`.

כלים: read_file, write_file, edit_file, list_dir, exec, web_search, web_fetch. אין כלי מחיקה כרגע.

הרשאות נאכפות כאן, לא באג'נט. בלי root כל נתיב חייב להיפתר בתוך allowed_dirs אחרי פתרון `..` וקישורים סמליים. עם root (מאומת בטוקן, ורק לאג'נט `root_capable`), allowed_dirs לא חל — חוץ מפרופיל `readonly`, שהוא תקרה גם מול root (ראו למטה). root הוא מתג בשיחה, לא משתמש root של מערכת ההפעלה.

פרופיל כלים פר־אג'נט נאכף כאן: `tool_profile: standard` הוא כל הכלים לפי רמות ה־config; `tool_profile: readonly` הוא רק `read_file` ו־`list_dir` — `write_file`/`edit_file`/`exec`/`web_search`/`web_fetch` נדחים כאן גם עם root תקף. פרופיל לא מוכר נכשל סגור וכל קריאה של האג'נט נדחית. עם `readonly` אפשר גם `read_scope: system`: קריאה ורישום בכל עץ המערכת (שורש המערכת נגזר מה־config, ההורה של `config/`), בנתיב מוחלט או יחסי לשורש, בלי Root זמני ובלי הרחבת `allowed_dirs` זמנית — זה מצב הסקירה הרחבה הנתמך של Code Review. נתיבים רגישים נשארים בחוץ גם אז: `secrets.json` וקבצי טוקן, `.env` וחומר מפתח (`*.pem`/`*.key`/`id_rsa*`), `.git`, עצי `logs/` ו־`data/`, וכל `conversations/`/`workspace/`/`memory.md`/`checkpoint.json` של אג'נטים אחרים (הארגז וה־workspace של האג'נט עצמו נשארים נגישים כרגיל); `list_dir` בטווח הרחב גם לא מציג אותם בשם. כתיבה תמיד נשארת בארגז השיחה וב־workspace של האג'נט. `read_scope: system` בלי `readonly` נדחה (נכשל סגור, גם בטעינת config). קדימות הגדרה: מפתח ב־`agent.json` גובר על זרע `config/system.json`, מפתח חסר נופל לזרע (כך תיקיית Code Review ישנה בלי `tool_profile` מקבלת readonly מהזרע), ו־`agent.json` פגום נכשל סגור. רמות ב־config: always, allowed_dir, root, disabled (כיבוי כלי, גם עם root; כלי מושבת גם לא מוצג ב־`/tools`) — כרגע exec הוא allowed_dir. תוצאות נחתכות ל־result_limit_chars. כל קריאה נרשמת ל־log_file: מי, כלי, root, `outcome` (approved / rejected / error / root_denied / unauthorized / unknown_tool), תקציר. שדה `approved` הישן נשמר ומשמעותו outcome=approved בלבד — שגיאת כלי לא נרשמת כמאושרת.

exec בלי root רץ בארגז חול bubblewrap: רק allowed_dirs כתיבה, מערכת קריאה בלבד, בלי /etc (חוץ מ־`/etc/ssl` לקריאה, תעודות CA), בלי בית, ובלי רשת ישירה. הדלת היחידה לרשת היא פרוקסי רשימת־היתר (`src/netproxy.py`): בתוך הארגז `https_proxy` מצביע למעביר מקומי (`src/proxy_forwarder.py`) שמעביר לסוקט יוניקס שנקשר מבחוץ, והפרוקסי בחוץ מחבר רק למארחים ב־`exec_network_allowlist` (ברירת מחדל: גיטהב, PyPI, crates.io (`crates.io`, `index.crates.io`, `static.crates.io`), Maven Central (`repo.maven.apache.org`, `repo1.maven.org`), Google Maven (`dl.google.com`, `maven.google.com`), Gradle (`plugins.gradle.org`, `plugins-artifacts.gradle.org`, `services.gradle.org`, `downloads.gradle.org`), JetBrains (`packages.jetbrains.team`, `maven.pkg.jetbrains.space`, `download.jetbrains.com`)) בפורט 443; כל השאר מקבל 403. DNS נפתר בחוץ, לא בארגז, ורק כתובות ציבוריות מחויגות. הסרת משתני הפרוקסי לא עוזרת: למרחב הרשת של הארגז אין מוצא ואין DNS. רשימה ריקה ב־config = אין רשת בכלל. ככה `git clone`, `pip install`, `cargo test` ובניית Kotlin/Java עם Gradle עובדים בלי Root, ושום אתר אחר לא. בדיקת תיקיית עבודה לבדה אינה גבול, כי cat מתעלם ממנה. עם root הפקודה רצה ישירות. `exec_sandbox: false` לבדו לא מוריד את הגבול: exec בלי root נדחה (fail closed) אלא אם גם `exec_unsandboxed_ack: true` הוגדר במפורש; עם ה־ack הפקודה רצה ישירות, עם אזהרה בלוג השרת בכל קריאה, אזהרה בעליית השירות, וכותרת תוצאה UNSANDBOXED. ברירת המחדל (`exec_sandbox: true`) לא השתנתה. פלט exec נקרא בזרם עד תקרה של `exec_output_limit_bytes` (ברירת מחדל 256KB ל־stdout+stderr יחד); פקודה שמציפה נהרגת בתקרה ומוחזר מה שנכנס עם הערה, וגם timeout הורג את קבוצת התהליכים ומחזיר פלט חלקי. הפלט לא צובר ב־RAM בלי גבול.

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
רמה (כדי לכבות כלי מגדירים לו `disabled`; `root` רק דורש טוקן). שגיאות ללקוח גנריות: בלי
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

עדכון 2026-12-30 סבב 3 (tools): `edit_file` קורא וכותב בינארית —
סופי־שורה CRLF/CR נשמרים בדיוק מחוץ לטקסט שהוחלף (חיפוש עם
`\n` על קובץ CRLF מתאים את סופי־השורה של הקובץ), ותקרת
`edit_max_bytes` נאכפת בבתים בזמן הקריאה, לא בתווים.
`write_file` יוצר תיקיות־הורה רכיב־רכיב דרך fd עם `O_NOFOLLOW`
בלי root, כך symlink בנתיב לא יוצר תיקיות מחוץ ל־allowed_dirs
גם אם הוחלף אחרי בדיקת הנתיב. `exec_sandbox: false` בלי
`exec_unsandboxed_ack: true` מסרב ל־exec בלי root (ראו למעלה).
`web_search` מבדיל בין "המנוע ענה ולא מצא" (`No results for
this query.`) לבין כשל מנוע/רשת: כל ניסיון כושל נרשם בלוג
השרת, ואחרי הניסיונות מוחזרת שגיאה, לא "אין תוצאות" מזויף.
רמת `disabled` חדשה מכבה כלי באמת (מחליף את ההנחיה הישנה
לשים `root`, שרק דורש טוקן root). אופטימיזציות: ידית לוג
קבועה עם פתיחה מחדש אחרי רוטציה, מטמון allowed_dirs לפי
ה־config, בלי פתרון נתיב כפול ב־write/edit, מטמון טוקנים לפי
חותמת קובץ (רוטציה עדיין מיידית), ותקרת 32 threads במקביל
(חיבורים נוספים מחכים בתור). כניסת ה־csrf המתה הוסרה
מ־tokens; שירות זה מכיר רק internal/root.

עדכון היררכיית אג'נטים 2026-12-30: קריאת כלי נושאת גם `session`. בלי Root הגדר היא בדיוק ארגז השיחה (`conversations/<session>/files|attachments`) וה־workspace של אותו אג'נט; לא שיחה אחרת, לא אג'נט אחר, לא personality/memory. Root רק לאג'נט root_capable עם טוקן. אג'נט לא מוכר נדחה.

עדכון 2026-12-30 סבב תיקוני סקירת Code Review (tools): פרופיל כלים פר־אג'נט (`tool_profile: readonly` ל־Code Review — רק `read_file`/`list_dir`, שאר הכלים נדחים כאן גם עם root) וטווח קריאה רחב נתמך (`read_scope: system`, קריאה בכל עץ המערכת חוץ מנתיבים רגישים: סודות/טוקנים, `.env`/מפתחות, `.git`, `logs/`, `data/`, שיחות/זיכרון/workspace של אג'נטים אחרים), בלי Root זמני. פרופיל/טווח לא מוכרים וצירוף `standard`+`system` נכשלים סגור, גם בוולידציית config בטעינה. קדימות `agent.json` מול זרע config כמתואר למעלה.
