# Private AI — Android

אפליקציית אנדרואיד דקה סביב ממשק הווב הקיים. לא מעצבים ממשק מחדש:
האפליקציה פותחת את אותו ממשק במסך מלא, בלי שורת כתובת.

## איך זה עובד

- בתוך האפליקציה רץ צומת tsnet מקומי (`tsnet-android/`, ספריית
  Kotlin מעל gomobile AAR). הטלפון לא צריך אפליקציית Tailscale.
- WebView לא יכול לחייג דרך tsnet, ו־`shouldInterceptRequest` לא
  רואה גוף POST, לכן יש פרוקסי מקומי (`LocalProxy.kt`):
  ה־WebView טוען `http://127.0.0.1:<port>/`, והפרוקסי מעביר כל
  בקשה (שיטה, כותרות, גוף) דרך `TsnetClient` לממשק האמיתי
  ב־`https://local-ai-server.taild32d22.ts.net:10443/`.
- חבילה: `dev.privateai.app`, גרסה 1.0.1, arm64 בלבד (ה־AAR).
- הרשאות: INTERNET, ACCESS_NETWORK_STATE, התראות ושירות רקע
  (לשמירת הצומת חי ברקע). `allowBackup=false` — מצב הצומת
  והמפתח לא מגובים.

## התחברות ראשונה

בפתיחה ראשונה מופיע מסך חיבור מינימלי:

1. הדבק מפתח Tailscale (`tskey-auth-…` מה־admin console,
   Settings → Keys) ולחץ "חבר עם מפתח", או
2. לחץ "התחברות בדפדפן" והתחבר בחשבון שלך.

המפתח נשמר מוצפן ב־Android Keystore (`SecureStore.kt`).
אחרי ההתחברות הראשונה מצב הצומת נשמר ב־`filesDir/tsnet`,
והאפליקציה נכנסת ישר לממשק בלי מפתח. הצומת מופיע ב־tailnet
בשם `private-ai-phone`.

## בנייה

```bash
./build-apk.sh   # → private-ai.apk
```

בנייה ידנית (kotlinc + aapt2 + d8) כי דימון Gradle לא שורד
בסביבת הבנייה כאן. קבצי Gradle נשארים ל־Android Studio.
ה־APK חתום במפתח debug שנוצר ב־`build/manual/debug.keystore`;
שדרוג עתידי חייב אותה חתימה כדי לא לאבד נתוני אפליקציה.

## תיקון 1.0.1: חיבור עם מפתח

ב־1.0.0 האפליקציה התחילה את הצומת בלי מפתח בפתיחה ראשונה, ויצרה
state לא מאומת. מפתח שהודבק אחר כך לא חל על state קיים, והצומת
נשאר `Stopped`. ב־1.0.1: לא מתחילים צומת במצב נקי לפני שיש מפתח,
חיבור עם מפתח מוחק state ישן ומתחיל נקי (`startFreshWithAuthKey`),
עצירה מחכה שהגשר באמת עצר, ושגיאות מוצגות במסך החיבור במקום
"מתחבר… (Stopped)".
