package dev.privateai.app
import android.app.*
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
/** Foreground service while generation runs; local notification if app is background when answer lands. No FCM. */
class GenerationService : Service() {
    override fun onBind(i: Intent?): IBinder? = null
    override fun onStartCommand(i: Intent?, f: Int, id: Int): Int {
        ensureChannel(this)
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.mipmap.ic_launcher).setContentTitle("Private AI")
            .setContentText("המוח עונה…").setContentIntent(open).setOngoing(true).build()
        startForeground(42, n); return START_STICKY
    }
    companion object {
        const val CHANNEL = "answers"
        fun ensureChannel(c: Context) {
            val nm = c.getSystemService(NotificationManager::class.java)
            if (nm.getNotificationChannel(CHANNEL) == null)
                nm.createNotificationChannel(NotificationChannel(CHANNEL, "תשובות", NotificationManager.IMPORTANCE_DEFAULT))
        }
        fun start(c: Context) { runCatching { c.startForegroundService(Intent(c, GenerationService::class.java)) } }
        fun stop(c: Context) { runCatching { c.stopService(Intent(c, GenerationService::class.java)) } }
        fun answered(c: Context, agent: String, text: String) {
            ensureChannel(c)
            val open = PendingIntent.getActivity(c, 1, Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), PendingIntent.FLAG_IMMUTABLE)
            val clean = text.replace(Regex("[#>*`_\\[\\]]"), "").trim().take(180)
            val n = Notification.Builder(c, CHANNEL).setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle("$agent ענה").setContentText(clean)
                .setStyle(Notification.BigTextStyle().bigText(clean))
                .setContentIntent(open).setAutoCancel(true).build()
            c.getSystemService(NotificationManager::class.java).notify(43, n)
        }
    }
}
