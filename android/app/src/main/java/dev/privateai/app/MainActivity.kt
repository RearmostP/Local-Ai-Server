package dev.privateai.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import dev.tsnetandroid.TsnetClient
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/**
 * Thin wrapper: the existing web interface, full screen, reached through
 * an embedded tsnet node so the phone needs no Tailscale app.
 *
 * First launch shows a minimal native connect screen (auth key, or
 * browser login). Once the node is connected, the WebView loads the
 * interface through LocalProxy and the native screen never shows again
 * unless the node loses its login.
 */
class MainActivity : Activity() {

    private val scope = CoroutineScope(Dispatchers.Main)
    private lateinit var client: TsnetClient
    private lateinit var store: SecureStore
    private lateinit var proxy: LocalProxy
    private var statusJob: Job? = null
    private var webView: WebView? = null
    private var fileCallback: ValueCallback<Array<Uri>>? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = SecureStore(this)
        client = TsnetClient(
            context = this,
            config = TsnetClient.Config(
                hostname = "private-ai-phone",
                foregroundService = true,
                notificationTitle = "Private AI",
                notificationText = "החיבור לשרת פעיל",
            ),
        )
        proxy = LocalProxy(client, UPSTREAM)
        requestNotificationPermission()
        val savedKey = store.authKey()
        val hasState = File(filesDir, "tsnet").list()?.isNotEmpty() == true
        when {
            // Already logged in once: saved state reconnects by itself.
            store.connectedOnce() -> {
                showConnectScreen("מתחבר…")
                startNode(null)
            }
            // A key was entered but the node never connected (v1.0.0
            // started without a key first, so the key was ignored).
            // Retry it on a fresh state dir.
            !savedKey.isNullOrBlank() -> {
                showConnectScreen("מתחבר עם המפתח…")
                startNodeWithKey(savedKey)
            }
            // Saved state without a key: browser login may resume.
            hasState -> {
                showConnectScreen("מתחבר…")
                startNode(null)
            }
            // Fresh install: do NOT start the node yet. Starting
            // without a key creates unauthenticated state, and an
            // auth key entered afterwards is ignored on that state.
            else -> showConnectScreen(
                "הדבק מפתח Tailscale ולחץ \"חבר עם מפתח\", או התחבר בדפדפן.",
            )
        }
    }

    private fun startNodeWithKey(authKey: String) {
        scope.launch {
            runCatching { client.startFreshWithAuthKey(authKey) }
                .onFailure { showConnectScreen("שגיאת התחלה: ${it.message}") }
        }
        watchStatus()
    }

    private fun startNode(authKey: String?) {
        scope.launch {
            runCatching { client.start(authKey) }
                .onFailure { showConnectScreen("שגיאת התחלה: ${it.message}") }
        }
        watchStatus()
    }

    private var stoppedSinceMs: Long = 0

    private fun watchStatus() {
        statusJob?.cancel()
        statusJob = scope.launch {
            client.statusFlow().collect { status ->
                when {
                    status.isConnected -> {
                        stoppedSinceMs = 0
                        store.setConnectedOnce()
                        showWebInterface()
                    }
                    status.needsLogin -> {
                        showConnectScreen(
                            "צריך התחברות. הדבק מפתח, או התחבר בדפדפן.",
                            status.authUrl,
                        )
                    }
                    status.state == "NeedsMachineAuth" ->
                        showConnectScreen(
                            "המכשיר מחכה לאישור ב־Tailscale admin console.",
                        )
                    status.error.isNotEmpty() ->
                        showConnectScreen("שגיאה: ${status.error}")
                    status.state == "Stopped" && webView == null -> {
                        // Transient during restart; only surface it as
                        // an error if the node stays stopped.
                        if (stoppedSinceMs == 0L) {
                            stoppedSinceMs = System.currentTimeMillis()
                        }
                        if (System.currentTimeMillis() - stoppedSinceMs > 4_000) {
                            val detail = status.lastLog.ifBlank { "אין פרטים מהצומת" }
                            showConnectScreen(
                                "החיבור עצר (Stopped). $detail\n" +
                                    "בדוק שהמפתח תקין ונסה שוב.",
                            )
                        }
                    }
                    else -> if (webView == null) {
                        stoppedSinceMs = 0
                        val detail = status.lastLog.takeIf { it.isNotBlank() }
                            ?.let { " — $it" }.orEmpty()
                        showConnectScreen("מתחבר… (${status.state})$detail")
                    }
                }
            }
        }
    }

    // -- connect screen (native, minimal, only before first login) -------

    private var connectStatus: TextView? = null
    private var authKeyInput: EditText? = null

    private fun showConnectScreen(message: String, authUrl: String = "") {
        if (webView != null) return
        if (connectStatus == null) {
            val title = TextView(this).apply {
                text = "Private AI"
                textSize = 28f
                setTextColor(Color.parseColor("#F5F5F7"))
                gravity = Gravity.CENTER
            }
            connectStatus = TextView(this).apply {
                textSize = 15f
                setTextColor(Color.parseColor("#8E8E93"))
                gravity = Gravity.CENTER
            }
            authKeyInput = EditText(this).apply {
                hint = "מפתח Tailscale (tskey-auth-…)"
                inputType = InputType.TYPE_CLASS_TEXT or
                    InputType.TYPE_TEXT_VARIATION_PASSWORD
                setTextColor(Color.parseColor("#F5F5F7"))
                setHintTextColor(Color.parseColor("#8E8E93"))
            }
            val connectButton = Button(this).apply {
                text = "חבר עם מפתח"
                setOnClickListener {
                    // Pasted keys often carry spaces/newlines; strip them.
                    val key = authKeyInput?.text.toString()
                        .filterNot { it.isWhitespace() }
                    if (key.isEmpty()) {
                        connectStatus?.text = "הדבק מפתח קודם"
                        return@setOnClickListener
                    }
                    if (!key.startsWith("tskey-auth-")) {
                        connectStatus?.text =
                            "זה לא נראה כמו מפתח התחברות. מפתח תקין מתחיל " +
                            "ב־tskey-auth- (מ־Tailscale admin, Settings, Keys)."
                        return@setOnClickListener
                    }
                    store.saveAuthKey(key)
                    connectStatus?.text = "מתחבר עם המפתח…"
                    // A key only applies on a fresh state dir: this
                    // logs out, stops, deletes old state, then starts.
                    startNodeWithKey(key)
                }
            }
            val browserButton = Button(this).apply {
                text = "התחברות בדפדפן"
                setOnClickListener {
                    val url = browserAuthUrl
                    if (url.isNotEmpty()) {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                    } else {
                        connectStatus?.text = "מחכה לקישור התחברות…"
                        startNode(null)
                    }
                }
            }
            val layout = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER
                setPadding(64, 64, 64, 64)
                setBackgroundColor(Color.parseColor("#0A0A0A"))
                addView(title, params())
                addView(connectStatus, params())
                addView(authKeyInput, params())
                addView(connectButton, params())
                addView(browserButton, params())
            }
            setContentView(layout)
        }
        if (authUrl.isNotEmpty()) browserAuthUrl = authUrl
        connectStatus?.text = message
    }

    private var browserAuthUrl: String = ""

    private fun params() = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT)
        .apply { topMargin = 24 }

    // -- web interface ----------------------------------------------------

    @SuppressLint("SetJavaScriptEnabled")
    private fun showWebInterface() {
        if (webView != null) return
        val port = proxy.start()
        val view = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#0A0A0A"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            settings.mediaPlaybackRequiresUserGesture = false
            webViewClient = WebViewClient()
            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(
                    webView: WebView?,
                    callback: ValueCallback<Array<Uri>>?,
                    params: FileChooserParams?,
                ): Boolean {
                    fileCallback?.onReceiveValue(null)
                    fileCallback = callback
                    val intent = params?.createIntent()
                        ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                            type = "*/*"
                            addCategory(Intent.CATEGORY_OPENABLE)
                        }
                    return runCatching {
                        startActivityForResult(intent, FILE_REQUEST)
                        true
                    }.getOrElse {
                        fileCallback = null
                        false
                    }
                }
            }
        }
        webView = view
        setContentView(view)
        view.loadUrl("http://127.0.0.1:$port/")
    }

    @Deprecated("WebView file chooser result")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != FILE_REQUEST) return
        val uris = when {
            resultCode != RESULT_OK -> null
            data?.clipData != null -> Array(data.clipData!!.itemCount) {
                data.clipData!!.getItemAt(it).uri
            }
            data?.data != null -> arrayOf(data.data!!)
            else -> null
        }
        fileCallback?.onReceiveValue(uris)
        fileCallback = null
    }

    @Deprecated("Back goes through WebView history first")
    override fun onBackPressed() {
        val view = webView
        if (view != null && view.canGoBack()) view.goBack()
        else super.onBackPressed()
    }

    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }

    private companion object {
        const val UPSTREAM = "https://local-ai-server.taild32d22.ts.net:10443"
        const val FILE_REQUEST = 1001
    }
}
