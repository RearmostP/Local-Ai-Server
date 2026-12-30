# Changelog

שינויים לפי תאריך, במקום קבצי .bak בתיקיות השירותים.
גיבויי .bak ישנים מהשרת החי עוברים לארכיון מחוץ לעץ הקוד.

## 2026-12-30, סקירת קוד סבב 3

- `shared/central_config.py` אחד לכל השירותים, shim דק בכל שירות.
  כל שירות מקבל רק את הסעיף שלו מ-system.json, ו-log_file
  מצביע ללוג של אותו שירות.
- model-manager: פירוק engines.py, loopback fail-closed,
  מצב loading/loaded אמין, cache ל-refresh, שינה מחוץ לנעילה.
- agents: רשימת שיחות בלי קריאת כל שיחה, default_agent
  מהקונפיג, root בלי טוקן נדחה בקול.
- tools: edit_file שומר CRLF, exec בלי sandbox נדחה ל-non-root,
  רמת disabled אמיתית לכלי.
- web: apiGet בודק סטטוס, polling אחד, החלפת אג'נט מאפסת שיחה.
