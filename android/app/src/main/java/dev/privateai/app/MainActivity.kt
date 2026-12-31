package dev.privateai.app
import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.Dialog
import android.content.*
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.text.Editable
import android.text.TextWatcher
import android.util.Base64
import android.view.*
import android.view.animation.AnimationUtils
import android.widget.*
import dev.tsnetandroid.TsnetClient
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.UUID

class MainActivity : Activity() {
    private val scope = CoroutineScope(Dispatchers.Main + SupervisorJob())
    private lateinit var client: TsnetClient
    private lateinit var api: ApiClient
    private lateinit var store: SecureStore
    private var connected = false
    private var foreground = true
    private var agents = JSONArray()
    private var agentId = ""; private var agentName = ""
    private var session = "app-" + System.currentTimeMillis()
    private var rootMode = false
    private var sending = false; private var stopping = false
    private var requestId = ""; private var streamJob: Job? = null
    private var attachment: JSONObject? = null
    private var engines = JSONObject(); private var selectedEngine = ""
    private var engineBusy = false
    private var settingsView = "home"; private var pollJob: Job? = null
    private var templates = JSONArray(); private var editingAgentId = ""
    private var memoryAgentId = ""; private var memoryBusy = false
    private var memoryEnabled = true; private var memoryRendering = false; private var memorySeq = 0
    private var searchJob: Job? = null; private var browserAuthUrl = ""
    private var stoppedSince = 0L
    private var swipeDownX = 0f; private var swipeDownY = 0f
    private var swipeTracking = false; private var swipeHandled = false

    private fun <T : View> v(id: Int): T = findViewById(id)
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        store = SecureStore(this)
        client = TsnetClient(this, TsnetClient.Config(hostname = "private-ai-phone", foregroundService = true,
            notificationTitle = "Private AI", notificationText = "החיבור לשרת פעיל"))
        api = ApiClient(client)
        requestNotificationPermission(); bindChat(); bindConnect()
        val key = store.authKey(); val hasState = File(filesDir, "tsnet").list()?.isNotEmpty() == true
        when {
            store.connectedOnce() -> { connectMsg("מתחבר…"); startNode(null) }
            !key.isNullOrBlank() -> { connectMsg("מתחבר עם המפתח…"); startNodeKey(key) }
            hasState -> { connectMsg("מתחבר…"); startNode(null) }
            else -> connectMsg("הדבק מפתח Tailscale ולחץ \"חבר עם מפתח\", או התחבר בדפדפן.")
        }
    }
    // Swipe left anywhere on the chat (except the composer) opens the
    // sidebar; swipe right while it is open closes it. Mostly-horizontal
    // movement only, so vertical scrolling is untouched.
    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        val chat = findViewById<View>(R.id.chatScreen)
        val settings = findViewById<View>(R.id.settingsScreen)
        if (chat == null || chat.visibility != View.VISIBLE || settings?.visibility == View.VISIBLE)
            return super.dispatchTouchEvent(ev)
        when (ev.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                swipeTracking = !isTouchInside(R.id.commandBar, ev)
                swipeDownX = ev.x; swipeDownY = ev.y; swipeHandled = false
            }
            MotionEvent.ACTION_MOVE -> if (swipeTracking && !swipeHandled) {
                val dx = ev.x - swipeDownX; val dy = ev.y - swipeDownY
                val threshold = 72f * resources.displayMetrics.density
                if (kotlin.math.abs(dx) > threshold && kotlin.math.abs(dx) > kotlin.math.abs(dy) * 1.4f) {
                    val sidebarOpen = v<View>(R.id.sidebar).visibility == View.VISIBLE
                    if (!sidebarOpen && dx < 0) { toggleSidebar(true); swipeHandled = true }
                    else if (sidebarOpen && dx > 0) { toggleSidebar(false); swipeHandled = true }
                }
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                val handled = swipeHandled
                swipeTracking = false; swipeHandled = false
                if (handled) return true
            }
        }
        if (swipeHandled) return true
        return super.dispatchTouchEvent(ev)
    }
    private fun isTouchInside(id: Int, ev: MotionEvent): Boolean {
        val view = findViewById<View>(id) ?: return false
        if (view.visibility != View.VISIBLE) return false
        val loc = IntArray(2); view.getLocationOnScreen(loc)
        return ev.rawX >= loc[0] && ev.rawX <= loc[0] + view.width &&
            ev.rawY >= loc[1] && ev.rawY <= loc[1] + view.height
    }
    override fun onStart() { super.onStart(); foreground = true }
    override fun onStop() { super.onStop(); foreground = false }
    override fun onDestroy() { pollJob?.cancel(); super.onDestroy() }
    @Deprecated("back") override fun onBackPressed() {
        when {
            v<View>(R.id.settingsScreen).visibility == View.VISIBLE -> settingsBack()
            v<View>(R.id.sidebar).visibility == View.VISIBLE -> toggleSidebar(false)
            else -> super.onBackPressed()
        }
    }
    private fun requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
    }
    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()
    private fun copy(text: String) {
        (getSystemService(CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("Private AI", text)); toast("הועתק")
    }
    // ---------- connect ----------
    private fun connectMsg(s: String) { v<TextView>(R.id.connectStatus).text = s }
    private fun bindConnect() {
        v<Button>(R.id.connectKeyBtn).setOnClickListener {
            val key = v<EditText>(R.id.authKeyInput).text.toString().filterNot { it.isWhitespace() }
            if (!key.startsWith("tskey-auth-")) { connectMsg("מפתח תקין מתחיל ב־tskey-auth-"); return@setOnClickListener }
            store.saveAuthKey(key); connectMsg("מתחבר עם המפתח…"); startNodeKey(key)
        }
        v<Button>(R.id.connectBrowserBtn).setOnClickListener {
            if (browserAuthUrl.isNotEmpty()) startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(browserAuthUrl)))
            else { connectMsg("מחכה לקישור התחברות…"); startNode(null) }
        }
    }
    private fun startNodeKey(key: String) { scope.launch { runCatching { client.startFreshWithAuthKey(key) }.onFailure { connectMsg("שגיאת התחלה: ${it.message}") } }; watchStatus() }
    private fun startNode(key: String?) { scope.launch { runCatching { client.start(key) }.onFailure { connectMsg("שגיאת התחלה: ${it.message}") } }; watchStatus() }
    private var watchJob: Job? = null
    private fun watchStatus() {
        if (watchJob?.isActive == true) return
        watchJob = scope.launch {
            client.statusFlow().collect { st ->
                when {
                    st.isConnected -> { stoppedSince = 0; store.setConnectedOnce(); if (!connected) { connected = true; showChat() } }
                    connected -> {}
                    st.needsLogin -> { browserAuthUrl = st.authUrl; connectMsg("צריך התחברות. הדבק מפתח, או התחבר בדפדפן.") }
                    st.state == "NeedsMachineAuth" -> connectMsg("המכשיר מחכה לאישור ב־Tailscale admin console.")
                    st.error.isNotEmpty() -> connectMsg("שגיאה: ${st.error}")
                    st.state == "Stopped" -> {
                        if (stoppedSince == 0L) stoppedSince = System.currentTimeMillis()
                        if (System.currentTimeMillis() - stoppedSince > 4000)
                            connectMsg("החיבור עצר (Stopped). ${st.lastLog.ifBlank { "אין פרטים מהצומת" }}\nבדוק שהמפתח תקין ונסה שוב.")
                    }
                    else -> { stoppedSince = 0; connectMsg("מתחבר… (${st.state})" + if (st.lastLog.isNotBlank()) " — ${st.lastLog}" else "") }
                }
            }
        }
    }
    private fun showChat() {
        val connect = v<View>(R.id.connectScreen); val chat = v<View>(R.id.chatScreen)
        chat.visibility = View.VISIBLE; chat.startAnimation(AnimationUtils.loadAnimation(this, R.anim.fade_in))
        connect.animate().alpha(0f).setDuration(220).withEndAction { connect.visibility = View.GONE }.start()
        scope.launch { loadInitial() }
    }
    private suspend fun loadInitial() {
        runCatching {
            val a = api.get("/api/agents"); val s = api.get("/api/status")
            agents = a.optJSONArray("agents") ?: JSONArray(); engines = s
            val list = agentList(); val first = list.firstOrNull { it.optBoolean("default") } ?: list.firstOrNull()
            if (first != null) { agentId = first.optString("id"); agentName = first.optString("name") }
            v<Button>(R.id.agentPickerBtn).text = "$agentName ▾"
            val loaded = listOf("basalt", "ollama").any { engines.optJSONObject(it)?.optString("state") == "loaded" }
            val on = listOf("basalt", "ollama").any { engines.optJSONObject(it)?.optString("state") == "on" }
            clearMessages()
            addAgentMessage("שלום! אני $agentName. " + when { loaded -> "המוח טעון ומוכן."; on -> "המנוע דלוק אבל אין מודל טעון, אפשר לטעון בהגדרות, מנוע ומודלים."; else -> "המוח כבוי כרגע, אפשר להדליק בהגדרות, מנוע ומודלים." }, animate = false)
            loadHistory()
        }.onFailure { clearMessages(); addAgentMessage("לא הצלחתי לטעון מהשרת: ${it.message}", animate = false) }
    }
    private fun agentList(): List<JSONObject> = (0 until agents.length()).map { agents.getJSONObject(it) }.filter { !it.optBoolean("root") }
    private fun agentById(id: String) = agentList().firstOrNull { it.optString("id") == id }
    private fun permText(a: JSONObject) = listOf(
        if (a.optString("tool_profile") == "readonly") "קריאה בלבד" else "כל הכלים",
        if (a.optString("read_scope") == "system") "קריאה בכל המערכת" else null,
        if (a.optBoolean("root_capable")) "Root אפשרי" else "בלי Root",
        if (!a.isNull("temperature")) "Temperature ${a.optDouble("temperature")}" else null,
        if (a.optBoolean("default")) "ברירת מחדל" else null).filterNotNull().joinToString(" · ")
    // ---------- chat UI ----------
    private fun bindChat() {
        v<ImageButton>(R.id.menuBtn).setOnClickListener { toggleSidebar(true) }
        v<View>(R.id.sidebarBackdrop).setOnClickListener { toggleSidebar(false) }
        v<Button>(R.id.agentPickerBtn).setOnClickListener { agentPicker() }
        v<Button>(R.id.newChatBtn).setOnClickListener { newChat(); toggleSidebar(false) }
        v<ImageButton>(R.id.rootBtn).setOnClickListener { toggleRoot() }
        v<Button>(R.id.settingsBtn).setOnClickListener { toggleSidebar(false); openSettings() }
        v<ImageButton>(R.id.attachBtn).setOnClickListener {
            startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply { type = "*/*"; addCategory(Intent.CATEGORY_OPENABLE) }, 1001)
        }
        v<Button>(R.id.attachClear).setOnClickListener { clearAttachment() }
        v<ImageButton>(R.id.sendBtn).setOnClickListener { if (sending) stopResponse() else sendMessage() }
        v<EditText>(R.id.promptInput).setOnEditorActionListener { _, _, _ -> if (!sending) sendMessage(); true }
        v<EditText>(R.id.searchInput).addTextChangedListener(object : TextWatcher {
            override fun afterTextChanged(s: Editable?) { searchJob?.cancel(); searchJob = scope.launch { delay(250); loadHistory() } }
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
        })
        v<ImageButton>(R.id.settingsBack).setOnClickListener { settingsBack() }
        v<ImageButton>(R.id.settingsClose).setOnClickListener { closeSettings() }
    }
    private fun toggleSidebar(open: Boolean) {
        val sb = v<View>(R.id.sidebar); val bd = v<View>(R.id.sidebarBackdrop)
        if (open) {
            bd.visibility = View.VISIBLE; sb.visibility = View.VISIBLE
            sb.startAnimation(AnimationUtils.loadAnimation(this, R.anim.slide_in_right)); loadHistory()
        } else {
            bd.visibility = View.GONE
            sb.animate().translationX(sb.width.toFloat()).alpha(0f).setDuration(200).withEndAction {
                sb.visibility = View.GONE; sb.translationX = 0f; sb.alpha = 1f
            }.start()
        }
    }
    private fun toggleRoot() {
        rootMode = !rootMode
        v<View>(R.id.commandBar).setBackgroundResource(if (rootMode) R.drawable.bg_root else R.drawable.bg_input)
        v<ImageButton>(R.id.rootBtn).setBackgroundResource(if (rootMode) R.drawable.bg_orange else R.drawable.bg_surface2)
        toast(if (rootMode) "מצב Root פעיל — פקודות בהרשאות מלאות" else "מצב Root כובה")
    }
    private fun agentPicker() {
        val list = agentList(); if (list.isEmpty()) { toast("אין אג׳נטים זמינים"); return }
        val (dialog, sheet) = bottomSheet(R.layout.sheet_agent_picker)
        val box = sheet.findViewById<LinearLayout>(R.id.sheetAgentList)
        list.forEach { a ->
            val active = a.optString("id") == agentId
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
                if (active) setBackgroundResource(R.drawable.bg_surface2)
                setPadding(36, 26, 36, 26)
                layoutParams = LinearLayout.LayoutParams(-1, -2).apply { setMargins(0, 0, 0, 6) }
                setOnClickListener { dialog.dismiss(); selectAgent(a.optString("id")) }
            }
            val main = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, -2, 1f)
            }
            main.addView(TextView(this).apply {
                text = a.optString("name"); textSize = 16f
                setTextColor(Color.parseColor("#F5F5F7"))
                if (active) setTypeface(typeface, android.graphics.Typeface.BOLD)
            })
            main.addView(TextView(this).apply {
                text = permText(a); textSize = 13f
                setTextColor(Color.parseColor("#8E8E93"))
            })
            row.addView(main)
            if (active) row.addView(TextView(this).apply {
                text = "✓"; textSize = 18f; setTextColor(Color.parseColor("#F59E0B"))
            })
            box.addView(row)
        }
        dialog.show()
    }
    private fun selectAgent(id: String) {
        if (id == agentId) return
        val a = agentById(id) ?: return
        agentId = id; agentName = a.optString("name"); session = "app-" + System.currentTimeMillis()
        clearAttachment(); v<Button>(R.id.agentPickerBtn).text = "$agentName ▾"
        clearMessages(); addAgentMessage("שלום! אני $agentName. שיחה חדשה מוכנה.")
        resetContext("agent"); loadHistory(); toast("האג׳נט הפעיל: $agentName")
    }
    private fun newChat() {
        session = "app-" + System.currentTimeMillis(); resetContext("new-conversation")
        clearMessages(); addAgentMessage("שיחה חדשה מוכנה."); loadHistory()
    }
    private fun resetContext(reason: String) {
        scope.launch { runCatching { api.post("/api/context/reset", JSONObject().put("agent", agentId).put("session", session).put("reason", reason)) } }
    }
    private fun clearMessages() = v<LinearLayout>(R.id.messages).removeAllViews()
    private fun scrollDown() { val s = v<ScrollView>(R.id.messagesScroll); s.post { s.fullScroll(View.FOCUS_DOWN) } }
    private fun animateIn(view: View) { view.startAnimation(AnimationUtils.loadAnimation(this, R.anim.fade_in)) }
    private fun addUserMessage(text: String) {
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.START }
        row.addView(TextView(this).apply {
            this.text = text; textSize = 16f; setTextColor(Color.parseColor("#F5F5F7"))
            setBackgroundResource(R.drawable.bg_user); setPadding(30, 20, 30, 20); setTextIsSelectable(true)
            layoutParams = LinearLayout.LayoutParams(-2, -2).apply { setMargins(60, 8, 0, 8) }
        })
        v<LinearLayout>(R.id.messages).addView(row); animateIn(row); scrollDown()
    }
    private class LiveMsg(val wrap: LinearLayout, val body: LinearLayout)
    private fun addAgentMessage(text: String, animate: Boolean = true): LiveMsg {
        val wrap = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(4, 10, 4, 10) }
        val body = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        wrap.addView(body); v<LinearLayout>(R.id.messages).addView(wrap)
        val live = LiveMsg(wrap, body); setLiveText(live, text, finish = true)
        if (animate) animateIn(wrap); scrollDown(); return live
    }
    private fun startLive(): LiveMsg {
        val wrap = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(4, 10, 4, 10) }
        val body = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        wrap.addView(body); v<LinearLayout>(R.id.messages).addView(wrap); animateIn(wrap)
        return LiveMsg(wrap, body)
    }
    private fun setLiveText(live: LiveMsg, text: String, finish: Boolean) {
        live.body.removeAllViews(); live.body.addView(MarkdownView.render(this, text) { copy(it) })
        if (finish) {
            val actions = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            actions.addView(ImageButton(this).apply {
                setImageResource(R.drawable.ic_copy); setBackgroundColor(Color.TRANSPARENT); setPadding(16, 16, 16, 16)
                contentDescription = "העתק הודעה"; setOnClickListener { copy(text) }; layoutParams = LinearLayout.LayoutParams(92, 92)
            })
            live.wrap.addView(actions)
        }
        scrollDown()
    }
    // ---------- attach / send / stream ----------
    private fun clearAttachment() { attachment = null; v<View>(R.id.attachChip).visibility = View.GONE }
    @Deprecated("file") override fun onActivityResult(req: Int, res: Int, data: Intent?) {
        super.onActivityResult(req, res, data)
        if (req != 1001 || res != RESULT_OK) return
        val uri = data?.data ?: return
        scope.launch(Dispatchers.IO) {
            runCatching {
                var name = "file"; var size = 0L
                contentResolver.query(uri, null, null, null, null)?.use { c ->
                    if (c.moveToFirst()) {
                        name = c.getString(c.getColumnIndexOrThrow(OpenableColumns.DISPLAY_NAME)) ?: name
                        size = c.getLong(c.getColumnIndexOrThrow(OpenableColumns.SIZE))
                    }
                }
                val bytes = contentResolver.openInputStream(uri)?.readBytes() ?: error("empty")
                if (bytes.size > 2 * 1024 * 1024) error("הקובץ גדול מדי, מקסימום 2MB")
                val type = contentResolver.getType(uri) ?: ""
                val isText = type.startsWith("text/") || Regex("""\.(txt|md|json|csv|log|py|js|ts|html|css|xml|ya?ml|ini|toml|sh)$""", RegexOption.IGNORE_CASE).containsMatchIn(name)
                val obj = JSONObject().put("name", name).put("type", type).put("size", if (size > 0) size else bytes.size)
                if (isText) {
                    var t = String(bytes, Charsets.UTF_8)
                    if (t.length > 50000) t = t.take(50000) + "\n[התוכן נחתך ל-50000 תווים ראשונים]"
                    obj.put("content_text", t).put("content_base64", JSONObject.NULL)
                } else obj.put("content_text", JSONObject.NULL).put("content_base64", Base64.encodeToString(bytes, Base64.NO_WRAP))
                withContext(Dispatchers.Main) {
                    attachment = obj
                    v<TextView>(R.id.attachName).text = "📎 $name · ${fmtSize(bytes.size.toLong())}"
                    v<View>(R.id.attachChip).visibility = View.VISIBLE; toast("צורף קובץ: $name")
                }
            }.onFailure { withContext(Dispatchers.Main) { toast(it.message ?: "צירוף נכשל") } }
        }
    }
    private fun fmtSize(n: Long) = when { n >= 1024 * 1024 -> "%.1f MB".format(n / 1048576.0); n >= 1024 -> "${n / 1024} KB"; else -> "$n B" }
    private fun setSendingUi() {
        val b = v<ImageButton>(R.id.sendBtn)
        b.setImageResource(if (sending) R.drawable.ic_stop else R.drawable.ic_send)
        b.setBackgroundResource(if (sending) R.drawable.bg_orange else R.drawable.bg_white)
        b.isEnabled = !stopping; b.contentDescription = if (sending) "עצור תשובה" else "שלח"
    }
    private fun stopResponse() {
        if (!sending || stopping) return; stopping = true; setSendingUi()
        val id = requestId; val a = agentId; val s = session
        scope.launch {
            val data = runCatching { api.post("/api/chat/stop", JSONObject().put("agent", a).put("session", s).put("request_id", id)) }.getOrNull()
            if (data?.optBoolean("cancelled") == true) toast("עוצר את התשובה…")
            delay(10000); if (sending && requestId == id) streamJob?.cancel()
        }
    }
    private fun sendMessage() {
        val input = v<EditText>(R.id.promptInput); val raw = input.text.toString(); val text = raw.trim()
        val att = attachment
        if ((text.isEmpty() && att == null) || sending) return
        if (agentId.isEmpty()) { toast("האג׳נט עוד לא נטען"); return }
        sending = true; stopping = false; requestId = UUID.randomUUID().toString(); setSendingUi()
        input.setText(""); clearAttachment()
        addUserMessage(if (att != null) (if (text.isNotEmpty()) "$text\n📎 ${att.optString("name")}" else "📎 ${att.optString("name")}") else text)
        val thinking = TextView(this).apply { this.text = "● ● ●"; textSize = 16f; setTextColor(Color.parseColor("#8E8E93")); setPadding(8, 14, 8, 14) }
        v<LinearLayout>(R.id.messages).addView(thinking); scrollDown()
        GenerationService.start(this)
        val started = System.currentTimeMillis(); val myAgent = agentId; val myName = agentName; val mySession = session; val myId = requestId
        streamJob = scope.launch {
            var live: LiveMsg? = null; var partial = ""; var done: JSONObject? = null; var buffer = ""
            try {
                val body = JSONObject().put("agent", myAgent).put("session", mySession).put("text", text)
                    .put("root", rootMode).put("attachment", att ?: JSONObject.NULL).put("request_id", myId).put("stream", true)
                api.streamChat(body).collect { chunk ->
                    buffer += chunk
                    while (true) {
                        val idx = buffer.indexOf("\n\n"); if (idx < 0) break
                        val block = buffer.substring(0, idx); buffer = buffer.substring(idx + 2)
                        block.lines().forEach { line ->
                            val t = line.trim(); if (!t.startsWith("data:")) return@forEach
                            val ev = runCatching { JSONObject(t.drop(5).trim()) }.getOrNull() ?: return@forEach
                            when (ev.optString("type")) {
                                "delta" -> { val d = ev.optString("text"); if (d.isNotEmpty()) {
                                    if (live == null) { v<LinearLayout>(R.id.messages).removeView(thinking); live = startLive() }
                                    partial += d; setLiveText(live!!, partial, finish = false)
                                } }
                                "tool" -> thinking.text = "● ● ●  משתמש בכלי: ${ev.optString("tool")}"
                                "done" -> done = ev.optJSONObject("result")
                            }
                        }
                    }
                }
                v<LinearLayout>(R.id.messages).removeView(thinking)
                val data = done ?: JSONObject()
                val secs = maxOf(1, (System.currentTimeMillis() - started) / 1000)
                addThought(if (data.optBoolean("stopped")) "נעצר אחרי ${secs}s" else "Thought for ${secs}s")
                val reply = data.optString("reply")
                when {
                    data.optBoolean("stopped") -> { val r = reply.ifBlank { partial.ifBlank { "[התשובה נעצרה]" } }
                        if (live != null) setLiveText(live!!, r, true) else addAgentMessage(r); loadHistory() }
                    reply.isNotBlank() -> { if (live != null) setLiveText(live!!, reply, true) else addAgentMessage(reply); loadHistory()
                        if (!foreground) GenerationService.answered(this@MainActivity, myName, reply) }
                    else -> { restoreInput(raw, att); addAgentMessage("לא התקבלה תשובה מהאג׳נט. ${data.optString("error", "נסה שוב.")} הטקסט והקובץ הוחזרו לשדה.") }
                }
            } catch (e: CancellationException) {
                v<LinearLayout>(R.id.messages).removeView(thinking)
                val secs = maxOf(1, (System.currentTimeMillis() - started) / 1000); addThought("נעצר אחרי ${secs}s")
                val r = if (partial.isNotBlank()) "$partial\n\n[התשובה נעצרה]" else "[התשובה נעצרה]"
                if (live != null) setLiveText(live!!, r, true) else addAgentMessage(r); loadHistory()
            } catch (e: Exception) {
                v<LinearLayout>(R.id.messages).removeView(thinking); restoreInput(raw, att)
                addAgentMessage("החיבור לשרת נכשל: ${e.message}. הטקסט והקובץ הוחזרו לשדה.")
            } finally {
                GenerationService.stop(this@MainActivity)
                if (requestId == myId) { sending = false; stopping = false; setSendingUi() }
            }
        }
    }
    private fun addThought(s: String) {
        v<LinearLayout>(R.id.messages).addView(TextView(this).apply {
            text = s; textSize = 12f; setTextColor(Color.parseColor("#8E8E93")); setPadding(8, 4, 8, 0)
        }); scrollDown()
    }
    private fun restoreInput(raw: String, att: JSONObject?) {
        val input = v<EditText>(R.id.promptInput); if (input.text.isEmpty()) input.setText(raw)
        if (att != null && attachment == null) { attachment = att
            v<TextView>(R.id.attachName).text = "📎 ${att.optString("name")}"; v<View>(R.id.attachChip).visibility = View.VISIBLE }
    }
    // ---------- history ----------
    private fun loadHistory() {
        if (agentId.isEmpty()) return
        val q = v<EditText>(R.id.searchInput).text.toString().trim()
        scope.launch {
            val box = v<LinearLayout>(R.id.historyList); box.removeAllViews()
            runCatching {
                val path = "/api/sessions?agent=" + ApiClient.enc(agentId) + if (q.isNotEmpty()) "&q=" + ApiClient.enc(q) else ""
                val sessions = api.get(path).optJSONArray("sessions") ?: JSONArray()
                if (sessions.length() == 0) box.addView(mutText(if (q.isNotEmpty()) "לא נמצאו שיחות" else "אין שיחות עדיין"))
                for (i in 0 until minOf(30, sessions.length())) {
                    val s = sessions.getJSONObject(i); val id = s.optString("id"); val title = s.optString("title", id)
                    box.addView(Button(this@MainActivity).apply {
                        text = title; isAllCaps = false; gravity = Gravity.START or Gravity.CENTER_VERTICAL
                        setTextColor(Color.parseColor("#F5F5F7")); textSize = 15f
                        setBackgroundResource(if (id == session) R.drawable.bg_surface2 else android.R.color.transparent)
                        setPadding(28, 18, 28, 18); layoutParams = LinearLayout.LayoutParams(-1, -2)
                        setOnClickListener { selectChat(id) }
                        setOnLongClickListener { chatActions(id, title); true }
                    })
                }
            }.onFailure { box.addView(mutText("ההיסטוריה לא זמינה כרגע")) }
        }
    }
    private fun mutText(s: String) = TextView(this).apply { text = s; setTextColor(Color.parseColor("#8E8E93")); setPadding(16, 14, 16, 14) }
    private fun selectChat(id: String) {
        toggleSidebar(false)
        scope.launch {
            runCatching {
                val data = api.get("/api/session?agent=" + ApiClient.enc(agentId) + "&session=" + ApiClient.enc(id))
                if (data.has("error")) error(data.optString("error"))
                session = id; resetContext("conversation"); clearMessages()
                val msgs = data.optJSONArray("messages") ?: JSONArray()
                for (i in 0 until msgs.length()) { val m = msgs.getJSONObject(i)
                    when (m.optString("role")) { "user" -> addUserMessage(m.optString("content")); "assistant" -> addAgentMessage(m.optString("content"), animate = false) } }
                if (msgs.length() == 0) addAgentMessage("שיחה ריקה.", animate = false)
                loadHistory()
            }.onFailure { toast("טעינת השיחה נכשלה"); loadHistory() }
        }
    }
    // Dark rounded bottom sheet in the app style, instead of the grey
    // default Android dialog. Slides up from the bottom edge.
    private fun bottomSheet(layoutRes: Int): Pair<Dialog, View> {
        val dialog = Dialog(this)
        val view = layoutInflater.inflate(layoutRes, null)
        dialog.setContentView(view)
        dialog.window?.apply {
            setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
            setLayout(WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.WRAP_CONTENT)
            setGravity(Gravity.BOTTOM)
            setWindowAnimations(R.style.SheetAnimation)
            setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        }
        return dialog to view
    }
    private fun chatActions(id: String, title: String) {
        val (dialog, sheet) = bottomSheet(R.layout.sheet_chat_actions)
        sheet.findViewById<TextView>(R.id.sheetTitle).text = title
        val input = sheet.findViewById<EditText>(R.id.sheetRenameInput)
        input.setText(title); input.setSelection(input.text.length)
        sheet.findViewById<Button>(R.id.sheetSaveBtn).setOnClickListener {
            val newTitle = input.text.toString().trim(); dialog.dismiss()
            scope.launch {
                val d = runCatching { api.post("/api/session/rename", JSONObject().put("agent", agentId).put("session", id).put("title", newTitle)) }.getOrNull()
                toast(if (d?.optBoolean("renamed") == true) "שם השיחה עודכן" else "שינוי השם נכשל"); loadHistory() }
        }
        sheet.findViewById<Button>(R.id.sheetSummarizeBtn).setOnClickListener { dialog.dismiss(); proposeMemory(id) }
        sheet.findViewById<Button>(R.id.sheetDeleteBtn).setOnClickListener {
            dialog.dismiss()
            scope.launch {
                val d = runCatching { api.post("/api/session/delete", JSONObject().put("agent", agentId).put("session", id)) }.getOrNull()
                if (d?.optBoolean("deleted") == true) { toast("השיחה נמחקה")
                    if (session == id) { session = "app-" + System.currentTimeMillis(); clearMessages(); addAgentMessage("שיחה חדשה מוכנה.") } }
                else toast("המחיקה נכשלה"); loadHistory() }
        }
        sheet.findViewById<Button>(R.id.sheetCancelBtn).setOnClickListener { dialog.dismiss() }
        dialog.show()
    }
    private fun proposeMemory(id: String) {
        toast("מסכם את השיחה לזיכרון…")
        scope.launch {
            val d = runCatching { api.post("/api/memory/propose", JSONObject().put("agent", agentId).put("session", id), 300) }.getOrNull()
            val proposal = d?.optString("proposal").orEmpty()
            if (proposal.isBlank()) { toast("הסיכום נכשל: ${d?.optString("error")}"); return@launch }
            val (dialog, sheet) = bottomSheet(R.layout.sheet_memory)
            val input = sheet.findViewById<EditText>(R.id.sheetMemoryInput)
            input.setText(proposal)
            sheet.findViewById<Button>(R.id.sheetMemorySaveBtn).setOnClickListener {
                val text = input.text.toString().trim(); dialog.dismiss()
                scope.launch {
                    val r = runCatching { api.post("/api/memory/approve", JSONObject().put("agent", agentId).put("session", id).put("proposal", text)) }.getOrNull()
                    toast(if (r?.optBoolean("written") == true) "נשמר בזיכרון האג׳נט" else "השמירה נכשלה") }
            }
            sheet.findViewById<Button>(R.id.sheetMemoryCancelBtn).setOnClickListener { dialog.dismiss() }
            dialog.show()
        }
    }
    // ---------- settings ----------
    private fun openSettings() {
        val s = v<View>(R.id.settingsScreen); s.visibility = View.VISIBLE
        s.startAnimation(AnimationUtils.loadAnimation(this, R.anim.slide_in_right))
        showSettings("home", "הגדרות"); refreshSettings(); startPolling()
    }
    private fun closeSettings() {
        pollJob?.cancel(); val s = v<View>(R.id.settingsScreen)
        s.animate().alpha(0f).translationY(40f).setDuration(180).withEndAction { s.visibility = View.GONE; s.alpha = 1f; s.translationY = 0f }.start()
    }
    private fun settingsBack() = when (settingsView) {
        "agent-create", "agent-edit" -> showSettings("agents", "ניהול אג׳נטים")
        "home" -> closeSettings()
        else -> showSettings("home", "הגדרות")
    }
    private fun inflate(id: Int): View {
        val content = v<LinearLayout>(R.id.settingsContent); content.removeAllViews()
        val view = layoutInflater.inflate(id, content, false); content.addView(view)
        view.startAnimation(AnimationUtils.loadAnimation(this, R.anim.fade_in)); return view
    }
    private fun showSettings(view: String, title: String) {
        settingsView = view; v<TextView>(R.id.settingsTitle).text = title
        when (view) {
            "home" -> { val r = inflate(R.layout.settings_home)
                r.findViewById<View>(R.id.rowConnection).setOnClickListener { showSettings("connection", "הגדרות חיבור") }
                r.findViewById<View>(R.id.rowAgents).setOnClickListener { showSettings("agents", "ניהול אג׳נטים") }
                r.findViewById<View>(R.id.rowMemory).setOnClickListener { showSettings("memory", "זיכרון") }
                r.findViewById<View>(R.id.rowHardware).setOnClickListener { showSettings("hardware", "מוניטור חומרה") }
                r.findViewById<View>(R.id.rowEngine).setOnClickListener { showSettings("engine", "מנוע ומודלים") }
                r.findViewById<View>(R.id.rowServer).setOnClickListener { showSettings("server", "תפעול השרת") } }
            "connection" -> { val r = inflate(R.layout.settings_connection)
                r.findViewById<Button>(R.id.checkConnBtn).setOnClickListener { refreshSettings() }; refreshSettings() }
            "hardware" -> { inflate(R.layout.settings_hardware)
                findViewById<Button>(R.id.emergencyBtn).setOnClickListener { emergencyConfirm() }; refreshSettings() }
            "engine" -> { inflate(R.layout.settings_engine)
                findViewById<Button>(R.id.engineOllama).setOnClickListener { setEngine("ollama") }
                findViewById<Button>(R.id.engineBasalt).setOnClickListener { setEngine("basalt") }
                findViewById<Button>(R.id.unloadBtn).setOnClickListener { unload() }; renderEngines(); refreshSettings() }
            "server" -> { inflate(R.layout.settings_server)
                findViewById<Button>(R.id.serverPower).setOnClickListener { toast("שולח פקודת הדלקה פיזית (Wake-on-LAN)...") }
                findViewById<Button>(R.id.serverSleep).setOnClickListener { toast("מעביר את השרת למצב שינה (Suspend)...") }
                findViewById<Button>(R.id.serverReboot).setOnClickListener { toast("מבצע אתחול (Reboot) לשרת...") }
                findViewById<Button>(R.id.serverShutdown).setOnClickListener { toast("שולח פקודת כיבוי (Shutdown)...") } }
            "agents" -> { inflate(R.layout.settings_agents)
                findViewById<Button>(R.id.createAgentOpen).setOnClickListener { showSettings("agent-create", "יצירת אג׳נט") }
                findViewById<Button>(R.id.editAgentOpen).setOnClickListener { showSettings("agent-edit", "עריכת אג׳נט") }
                renderAgentList(); refreshSettings() }
            "memory" -> { inflate(R.layout.settings_memory); bindMemory(); refreshSettings() }
            "agent-create" -> { inflate(R.layout.settings_agent_create); bindCreate() }
            "agent-edit" -> { inflate(R.layout.settings_agent_edit); bindEdit() }
        }
    }
    private fun startPolling() {
        pollJob?.cancel(); pollJob = scope.launch {
            while (isActive) { delay(2000)
                if (v<View>(R.id.settingsScreen).visibility != View.VISIBLE) break
                val loading = listOf("basalt", "ollama").any { engines.optJSONObject(it)?.optString("state") == "loading" }
                if (settingsView == "hardware" || loading || engineBusy) refreshSettings() }
        }
    }
    private fun refreshSettings() {
        scope.launch {
            val status = runCatching { api.get("/api/status") }.getOrNull()
            val memory = runCatching { api.get("/api/memory") }.getOrNull()
            val ag = runCatching { api.get("/api/agents") }.getOrNull()
            if (status != null && !status.has("error")) { engines = status; if (settingsView == "engine") renderEngines() }
            if (ag?.optJSONArray("agents") != null) {
                agents = ag.getJSONArray("agents")
                if (agentById(agentId) == null && agentList().isNotEmpty()) selectAgent(agentList()[0].optString("id"))
                agentName = agentById(agentId)?.optString("name") ?: agentName
                v<Button>(R.id.agentPickerBtn).text = "$agentName ▾"
                if (settingsView == "agents") renderAgentList()
                if (settingsView == "memory" && agentList().isNotEmpty() &&
                    (findViewById<Spinner>(R.id.memoryAgentSelect)?.adapter?.count ?: 0) == 0) bindMemory()
            }
            findViewById<TextView>(R.id.connStatus)?.text = if (status != null || memory != null || ag != null) "מחובר" else "לא מחובר"
            if (settingsView == "hardware") renderHardware(memory)
        }
    }
    private fun setBar(id: Int, pct: Double) { findViewById<ProgressBar>(id)?.progress = pct.toInt().coerceIn(0, 100) }
    private fun setVal(id: Int, s: String) { findViewById<TextView>(id)?.text = s }
    private fun renderHardware(m: JSONObject?) {
        if (m == null || m.has("error")) { listOf(R.id.gpuVal, R.id.vramVal, R.id.cpuVal, R.id.ramVal).forEach { setVal(it, "לא נמדד") }; return }
        val match = Regex("""([\d,]+)\s*MiB,\s*([\d,]+)\s*MiB""").find(m.optString("vram_total"))
        if (match != null) {
            val used = match.groupValues[1].replace(",", "").toDouble(); val total = match.groupValues[2].replace(",", "").toDouble()
            setVal(R.id.vramVal, "%.1f / %.1f GB".format(used / 1024, total / 1024)); setBar(R.id.vramBar, used / total * 100)
            val util = if (m.has("gpu_util_percent") && !m.isNull("gpu_util_percent")) m.optDouble("gpu_util_percent") else used / total * 100
            setVal(R.id.gpuVal, "${util.toInt()}%"); setBar(R.id.gpuBar, util)
        } else { setVal(R.id.vramVal, "לא נמדד"); setVal(R.id.gpuVal, "לא נמדד") }
        val cpu = m.optJSONObject("cpu")
        if (cpu != null && cpu.has("percent")) {
            val temp = if (cpu.has("temp_c") && !cpu.isNull("temp_c")) " · ${cpu.optDouble("temp_c").toInt()}°C" else ""
            setVal(R.id.cpuVal, "${cpu.optDouble("percent").toInt()}%$temp"); setBar(R.id.cpuBar, cpu.optDouble("percent"))
            val cores = cpu.optJSONArray("cores")
            if (cores != null && cores.length() > 0) {
                var mx = 0.0; for (i in 0 until cores.length()) mx = maxOf(mx, cores.optDouble(i))
                setVal(R.id.cpuSub, "${cores.length()} ליבות · עמוסה ביותר ${mx.toInt()}%")
            }
        } else setVal(R.id.cpuVal, "לא נמדד")
        val ram = m.optJSONObject("ram")
        val totalKb = ram?.optString("MemTotal")?.filter { it.isDigit() }?.toDoubleOrNull()
        val availKb = ram?.optString("MemAvailable")?.filter { it.isDigit() }?.toDoubleOrNull()
        if (totalKb != null && availKb != null && totalKb > 0) {
            setVal(R.id.ramVal, "%.1f / %.1f GB".format((totalKb - availKb) / 1048576, totalKb / 1048576))
            setBar(R.id.ramBar, (totalKb - availKb) / totalKb * 100)
        } else setVal(R.id.ramVal, "לא נמדד")
    }
    // engines
    private fun engineObj(id: String) = engines.optJSONObject(id) ?: JSONObject()
    private fun engineRunning(e: JSONObject) = e.optBoolean("up") || e.optString("state") in setOf("loaded", "loading", "on")
    private fun loadedModels(e: JSONObject): List<String> {
        val arr = e.optJSONArray("loaded_models"); val list = mutableListOf<String>()
        if (arr != null) for (i in 0 until arr.length()) arr.optString(i).takeIf { it.isNotBlank() }?.let { list.add(it) }
        if (list.isEmpty()) e.optString("model").takeIf { it.isNotBlank() }?.let { list.add(it) }
        return list
    }
    private fun shortModel(name: String): String {
        var base = name.substringAfterLast('/').substringBefore(':')
            .replace(Regex("""\.(gguf|ggml|safetensors|bin|basalt)$""", RegexOption.IGNORE_CASE), "")
        val drop = Regex("""^(uncensored|instruct|chat|gguf|stq|awq|gptq|f16|bf16|fp16|fp8|fp4|int8|int4|nf4|q\d.*|iq\d.*|\d+(\.\d+)?bpw|\d+gb|\d+bit)$""", RegexOption.IGNORE_CASE)
        val parts = base.split('-').toMutableList()
        while (parts.size > 1 && drop.matches(parts.last())) parts.removeAt(parts.lastIndex)
        base = parts.joinToString("-"); if (base.length > 30) base = base.take(29) + "…"
        return base
    }
    private fun renderEngines() {
        if (settingsView != "engine") return
        val b = engineObj("basalt"); val o = engineObj("ollama")
        val active = when {
            b.optString("state") == "loading" -> "basalt"; o.optString("state") == "loading" -> "ollama"
            b.optString("state") == "loaded" -> "basalt"; o.optString("state") == "loaded" -> "ollama"
            engineRunning(b) -> "basalt"; engineRunning(o) -> "ollama"; else -> "" }
        if (selectedEngine.isEmpty()) selectedEngine = active
        // Segmented control: active engine segment gets a white outline.
        // RTL: Ollama is the right segment, Basalt the left one.
        findViewById<Button>(R.id.engineBasalt)?.apply {
            val on = active == "basalt"
            setTextColor(Color.parseColor(if (on) "#F5F5F7" else "#8E8E93"))
            setTypeface(typeface, if (on) android.graphics.Typeface.BOLD else android.graphics.Typeface.NORMAL)
            setBackgroundResource(if (on) R.drawable.bg_segment_left_active else android.R.color.transparent)
            text = "Basalt" + stateSuffix(b) }
        findViewById<Button>(R.id.engineOllama)?.apply {
            val on = active == "ollama"
            setTextColor(Color.parseColor(if (on) "#F5F5F7" else "#8E8E93"))
            setTypeface(typeface, if (on) android.graphics.Typeface.BOLD else android.graphics.Typeface.NORMAL)
            setBackgroundResource(if (on) R.drawable.bg_segment_right_active else android.R.color.transparent)
            text = "Ollama" + stateSuffix(o) }
        val loaded = when { b.optString("state") == "loaded" -> loadedModels(b); o.optString("state") == "loaded" -> loadedModels(o); else -> emptyList() }
        findViewById<TextView>(R.id.activeModel)?.text = when {
            b.optString("state") == "loading" -> "טוען את Basalt..."; o.optString("state") == "loading" -> "טוען את Ollama..."
            loaded.isNotEmpty() -> loaded.joinToString(" + ") { shortModel(it) }; else -> "אין מודל טעון כרגע" }
        findViewById<Button>(R.id.unloadBtn)?.isEnabled = loaded.isNotEmpty() && !engineBusy
        val box = findViewById<LinearLayout>(R.id.modelList) ?: return; box.removeAllViews()
        val id = selectedEngine; val e = engineObj(id); val label = if (id == "basalt") "Basalt" else "Ollama"
        if (id.isEmpty() || !engineRunning(e)) { box.addView(mutText(if (id.isEmpty()) "אין מנוע פועל כרגע" else "$label כבוי כרגע")); return }
        val loadedHere = loadedModels(e); val names = mutableListOf<String>()
        e.optJSONArray("models")?.let { arr -> for (i in 0 until arr.length()) names.add(arr.optString(i)) }
        loadedHere.forEach { if (it !in names) names.add(it) }
        if (names.isEmpty()) box.addView(mutText("אין מודלים זמינים ב־$label"))
        names.forEach { name ->
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
                setBackgroundResource(R.drawable.bg_surface); setPadding(28, 18, 28, 18)
                layoutParams = LinearLayout.LayoutParams(-1, -2).apply { setMargins(0, 0, 0, 8) } }
            row.addView(TextView(this).apply { text = "${shortModel(name)} · $label"; setTextColor(Color.parseColor("#F5F5F7"))
                layoutParams = LinearLayout.LayoutParams(0, -2, 1f); setOnLongClickListener { toast(name); true } })
            val isLoaded = name in loadedHere
            row.addView(Button(this).apply { text = if (isLoaded) "Loaded" else "Load"; isEnabled = !isLoaded && !engineBusy
                textSize = 13f; minHeight = 0; isAllCaps = false
                setPadding((14 * resources.displayMetrics.density).toInt(), 0, (14 * resources.displayMetrics.density).toInt(), 0)
                layoutParams = LinearLayout.LayoutParams(-2, (36 * resources.displayMetrics.density).toInt())
                setTextColor(Color.parseColor("#F5F5F7")); setBackgroundResource(R.drawable.bg_surface2)
                setOnClickListener { loadModel(id, name) } })
            box.addView(row)
        }
    }
    private fun stateSuffix(e: JSONObject) = when (e.optString("state")) { "loaded" -> " ●"; "loading" -> " …"; "on" -> " ○"; else -> "" }
    private fun setEngine(id: String) {
        if (engineBusy) { toast("פעולת מנוע כבר רצה"); return }
        val e = engineObj(id)
        if (engineRunning(e) && e.optString("state") != "loading" && selectedEngine == id) {
            engineBusy = true; renderEngines(); toast("מכבה את $id...")
            scope.launch { val d = runCatching { api.post("/api/engine/stop", JSONObject().put("engine", id), 300) }.getOrNull()
                resetContext("engine"); engineBusy = false; refreshSettings()
                toast(if (d?.has("error") == true) "שגיאה: ${d.optString("error")}" else "$id כבוי") }
            return
        }
        selectedEngine = id
        if (engineRunning(e)) { renderEngines(); return }
        toast("מדליק את $id..."); startEngine(id, null, false)
    }
    private fun loadModel(id: String, name: String) { toast("טוען את ${shortModel(name)}..."); startEngine(id, name, true) }
    private fun startEngine(id: String, model: String?, expectLoaded: Boolean) {
        if (engineBusy) { toast("פעולת מנוע כבר רצה"); return }
        engineBusy = true; selectedEngine = id; renderEngines()
        scope.launch {
            val body = JSONObject().put("engine", id).put("model", model ?: JSONObject.NULL)
            val d = runCatching { api.post("/api/engine/start", body, 900) }.getOrNull()
            resetContext("engine"); engineBusy = false; refreshSettings()
            val state = d?.optString("state").orEmpty()
            toast(when { d == null -> "שגיאה: החיבור נכשל"; d.has("error") && state.isEmpty() -> "שגיאה: ${d.optString("error")}"
                state == "loading" -> "טוען..."; state == "loaded" -> "נטען"; state == "on" && !expectLoaded -> "דלוק, בלי מודל"
                else -> d.optString("error", "המנוע: $state") })
        }
    }
    private fun unload() {
        val active = when { engineObj("basalt").optString("state") == "loaded" -> "basalt"
            engineObj("ollama").optString("state") == "loaded" -> "ollama"; else -> "" }
        if (active.isEmpty() || engineBusy) { toast("אין מודל טעון כרגע"); return }
        engineBusy = true; renderEngines(); toast("פורק את המודל...")
        scope.launch { val d = runCatching { api.post("/api/engine/unload", JSONObject().put("engine", active), 300) }.getOrNull()
            resetContext("engine"); engineBusy = false; refreshSettings()
            toast(if (d?.has("error") == true) "שגיאה: ${d.optString("error")}" else "המודל נפרק, המנוע נשאר דלוק") }
    }
    private fun emergencyConfirm() {
        AlertDialog.Builder(this).setTitle("פריקת חירום?").setMessage("כל המנועים והמודלים ירדו מ־VRAM ו־RAM")
            .setPositiveButton("פרוק הכול") { _, _ ->
                if (engineBusy) { toast("פעולת מנוע כבר רצה"); return@setPositiveButton }
                engineBusy = true; toast("פריקת חירום: מוריד הכול מהזיכרון...")
                scope.launch { val d = runCatching { api.post("/api/engine/emergency-unload", JSONObject(), 900) }.getOrNull()
                    resetContext("engine"); engineBusy = false; refreshSettings()
                    if (d?.optBoolean("ok") == true) { val f = d.optJSONObject("freed")
                        toast("הכול נפרק · VRAM ${fmtFreed(f?.optDouble("vram_mib"))} · RAM ${fmtFreed(f?.optDouble("ram_mib"))}") }
                    else toast("שגיאה: ${d?.optString("error", "הפריקה לא הושלמה")}") }
            }.setNegativeButton("ביטול", null).show()
    }
    private fun fmtFreed(mib: Double?) = when { mib == null || mib.isNaN() -> "—"; mib >= 1024 -> "%.1f GB".format(mib / 1024); else -> "${mib.toInt()} MB" }
    // agent memory: automatic vector memory per agent (settings > זיכרון).
    // The selector picks whose memories are shown; it does not switch the
    // active chat agent. Global auto is the master switch, per-agent auto
    // can only turn one agent off under it.
    private fun bindMemory() {
        val list = agentList()
        val sel = findViewById<Spinner>(R.id.memoryAgentSelect) ?: return
        if (list.none { it.optString("id") == memoryAgentId })
            memoryAgentId = if (list.any { it.optString("id") == agentId }) agentId
                else list.firstOrNull()?.optString("id").orEmpty()
        sel.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item,
            list.map { it.optString("name") })
        val idx = list.indexOfFirst { it.optString("id") == memoryAgentId }
        if (idx >= 0) sel.setSelection(idx)
        sel.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(a: AdapterView<*>?, v: View?, pos: Int, id: Long) {
                val picked = list.getOrNull(pos)?.optString("id").orEmpty()
                if (picked.isNotEmpty() && picked != memoryAgentId) { memoryAgentId = picked; loadMemories() }
            }
            override fun onNothingSelected(a: AdapterView<*>?) {}
        }
        findViewById<Switch>(R.id.memoryGlobalAuto)?.setOnCheckedChangeListener { _, checked ->
            if (!memoryRendering) toggleMemory(global = true, checked) }
        findViewById<Switch>(R.id.memoryAgentAuto)?.setOnCheckedChangeListener { _, checked ->
            if (!memoryRendering) toggleMemory(global = false, checked) }
        findViewById<Button>(R.id.memoryAddBtn)?.setOnClickListener { addMemory() }
        if (list.isEmpty()) memoryStatus("אין אג׳נטים זמינים") else loadMemories()
    }
    private fun memoryStatus(msg: String?, error: Boolean = false) {
        findViewById<TextView>(R.id.memoryStatus)?.apply {
            text = msg.orEmpty()
            visibility = if (msg.isNullOrBlank()) View.GONE else View.VISIBLE
            setTextColor(Color.parseColor(if (error) "#FF453A" else "#8E8E93")) }
    }
    private fun loadMemories() {
        val target = memoryAgentId; if (target.isEmpty()) return
        val seq = ++memorySeq; memoryStatus("טוען זיכרונות…")
        scope.launch {
            val d = runCatching { api.get("/api/agent-memory/list?agent=" + ApiClient.enc(target)) }.getOrNull()
            if (seq != memorySeq || settingsView != "memory" || target != memoryAgentId) return@launch
            if (d == null || d.has("error")) {
                memoryStatus("טעינת הזיכרון נכשלה: " +
                    (d?.optString("error")?.ifBlank { "אין חיבור לשרת" } ?: "אין חיבור לשרת"), error = true)
                findViewById<LinearLayout>(R.id.memoryList)?.removeAllViews()
                findViewById<TextView>(R.id.memoryCount)?.text = ""
                return@launch
            }
            memoryStatus(null); renderMemories(d)
        }
    }
    private fun renderMemories(d: JSONObject) {
        memoryEnabled = d.optBoolean("enabled", true)
        val globalAuto = d.optBoolean("global_auto"); val agentAuto = d.optBoolean("auto")
        memoryRendering = true
        findViewById<Switch>(R.id.memoryGlobalAuto)?.apply {
            isChecked = globalAuto; isEnabled = memoryEnabled && !memoryBusy }
        findViewById<Switch>(R.id.memoryAgentAuto)?.apply {
            isChecked = agentAuto; isEnabled = memoryEnabled && !memoryBusy }
        memoryRendering = false
        findViewById<TextView>(R.id.memoryDisabledNote)?.visibility =
            if (memoryEnabled) View.GONE else View.VISIBLE
        val name = agentById(memoryAgentId)?.optString("name") ?: memoryAgentId
        findViewById<TextView>(R.id.memoryEffectiveNote)?.text = when {
            !memoryEnabled -> "הזיכרון האוטומטי כבוי בשרת"
            !globalAuto -> "המתג הכללי כבוי, אז לא נשמר אוטומטית לאף אג׳נט"
            !agentAuto -> "כבוי לאג׳נט $name, דלוק לשאר"
            else -> "פעיל לאג׳נט $name: עובדות מהשיחות נשמרות אוטומטית" }
        val memories = d.optJSONArray("memories") ?: JSONArray()
        findViewById<TextView>(R.id.memoryCount)?.text = when (memories.length()) {
            0 -> ""; 1 -> "זיכרון אחד"; else -> "${memories.length()} זיכרונות" }
        val box = findViewById<LinearLayout>(R.id.memoryList) ?: return; box.removeAllViews()
        if (memories.length() == 0) {
            box.addView(LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER_HORIZONTAL
                setBackgroundResource(R.drawable.bg_surface); setPadding(36, 44, 36, 44)
                addView(TextView(this@MainActivity).apply {
                    text = "אין עדיין זיכרונות לאג׳נט הזה"; textSize = 16f; gravity = Gravity.CENTER
                    setTextColor(Color.parseColor("#F5F5F7")) })
                addView(TextView(this@MainActivity).apply {
                    text = "עובדות שיישמרו אוטומטית מהשיחות יופיעו כאן, או הוסף אחת ידנית למעלה"
                    textSize = 13f; gravity = Gravity.CENTER; setPadding(0, 10, 0, 0)
                    setTextColor(Color.parseColor("#8E8E93")) })
            })
            return
        }
        for (i in 0 until memories.length()) {
            val m = memories.optJSONObject(i) ?: continue
            box.addView(memoryRow(m))
        }
    }
    private fun memoryRow(m: JSONObject): View {
        val id = m.optString("id"); val text = m.optString("text")
        val row = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL
            setBackgroundResource(R.drawable.bg_surface); setPadding(36, 28, 36, 28)
            layoutParams = LinearLayout.LayoutParams(-1, -2).apply { setMargins(0, 0, 0, 10) } }
        row.addView(TextView(this).apply { this.text = text; textSize = 15f
            setTextColor(Color.parseColor("#F5F5F7")); setTextIsSelectable(true) })
        val meta = listOf(fmtMemoryDate(m.optString("date")), memorySource(m.optString("source")))
            .filter { it.isNotBlank() }.joinToString(" · ")
        if (meta.isNotBlank()) row.addView(TextView(this).apply { this.text = meta; textSize = 13f
            setTextColor(Color.parseColor("#8E8E93")); setPadding(0, 12, 0, 0) })
        val actions = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; setPadding(0, 20, 0, 0) }
        actions.addView(memoryActionBtn("עריכה", "#F5F5F7") { editMemory(id, text) })
        actions.addView(Space(this).apply { layoutParams = LinearLayout.LayoutParams(20, 1) })
        actions.addView(memoryActionBtn("מחיקה", "#FF453A") { deleteMemoryConfirm(id, text) })
        row.addView(actions)
        return row
    }
    private fun memoryActionBtn(label: String, color: String, onClick: () -> Unit) =
        Button(this).apply {
            text = label; textSize = 13f; minHeight = 0; isAllCaps = false
            val pad = (16 * resources.displayMetrics.density).toInt()
            setPadding(pad, 0, pad, 0)
            layoutParams = LinearLayout.LayoutParams(-2, (36 * resources.displayMetrics.density).toInt())
            setTextColor(Color.parseColor(color)); setBackgroundResource(R.drawable.bg_surface2)
            setOnClickListener { if (!memoryBusy) onClick() } }
    private fun memorySource(s: String) = when (s.trim().lowercase()) {
        "" -> ""; "auto", "automatic", "extracted" -> "נשמר אוטומטית"
        "manual" -> "נוסף ידנית"; "summary" -> "מסיכום שיחה"; else -> s }
    private fun fmtMemoryDate(raw: String): String {
        val s = raw.trim(); if (s.isEmpty()) return ""
        val fmt = DateTimeFormatter.ofPattern("dd/MM/yyyy HH:mm")
        val zone = ZoneId.systemDefault()
        runCatching { return Instant.parse(s).atZone(zone).format(fmt) }
        runCatching { return OffsetDateTime.parse(s).atZoneSameInstant(zone).format(fmt) }
        runCatching { return LocalDateTime.parse(s).format(fmt) }
        runCatching { return LocalDate.parse(s).format(DateTimeFormatter.ofPattern("dd/MM/yyyy")) }
        s.toLongOrNull()?.let { val ms = if (it > 10_000_000_000L) it else it * 1000
            return Instant.ofEpochMilli(ms).atZone(zone).format(fmt) }
        return s.replace('T', ' ').take(16)
    }
    private fun setMemoryBusy(busy: Boolean) {
        memoryBusy = busy
        findViewById<Button>(R.id.memoryAddBtn)?.isEnabled = !busy
        findViewById<Switch>(R.id.memoryGlobalAuto)?.isEnabled = !busy && memoryEnabled
        findViewById<Switch>(R.id.memoryAgentAuto)?.isEnabled = !busy && memoryEnabled
    }
    private fun toggleMemory(global: Boolean, value: Boolean) {
        if (memoryBusy) return
        val target = memoryAgentId
        val body = if (global) JSONObject().put("auto", value)
            else JSONObject().put("agent", target).put("auto", value)
        setMemoryBusy(true)
        scope.launch {
            val d = runCatching { api.post("/api/agent-memory/toggle", body) }.getOrNull()
            setMemoryBusy(false)
            if (d == null || d.has("error"))
                toast("שינוי ההגדרה נכשל: ${d?.optString("error", "אין חיבור לשרת")}")
            else toast(when {
                global && value -> "הזיכרון האוטומטי הופעל לכל האג׳נטים"
                global -> "הזיכרון האוטומטי כובה לכל האג׳נטים"
                value -> "הזיכרון האוטומטי הופעל לאג׳נט הזה"
                else -> "הזיכרון האוטומטי כובה לאג׳נט הזה" })
            if (settingsView == "memory" && target == memoryAgentId) loadMemories()
        }
    }
    private fun addMemory() {
        if (memoryBusy) return
        val input = findViewById<EditText>(R.id.memoryAddInput) ?: return
        val text = input.text.toString().trim()
        if (text.isEmpty()) { toast("כתוב עובדה לזיכרון"); return }
        if (memoryAgentId.isEmpty()) { toast("אין אג׳נט נבחר"); return }
        val target = memoryAgentId; setMemoryBusy(true)
        scope.launch {
            val d = runCatching { api.post("/api/agent-memory/add",
                JSONObject().put("agent", target).put("text", text)) }.getOrNull()
            setMemoryBusy(false)
            if (d == null || d.has("error"))
                toast("ההוספה נכשלה: ${d?.optString("error", "אין חיבור לשרת")}")
            else {
                if (target == memoryAgentId) input.setText("")
                toast("נוסף לזיכרון")
                if (settingsView == "memory" && target == memoryAgentId) loadMemories()
            }
        }
    }
    private fun editMemory(id: String, current: String) {
        val target = memoryAgentId
        val (dialog, sheet) = bottomSheet(R.layout.sheet_memory_edit)
        val input = sheet.findViewById<EditText>(R.id.sheetMemoryEditInput)
        input.setText(current); input.setSelection(input.text.length)
        sheet.findViewById<Button>(R.id.sheetMemoryEditSaveBtn).setOnClickListener {
            val text = input.text.toString().trim()
            if (text.isEmpty()) { toast("הזיכרון לא יכול להיות ריק"); return@setOnClickListener }
            dialog.dismiss(); if (text == current) return@setOnClickListener
            setMemoryBusy(true)
            scope.launch {
                val d = runCatching { api.post("/api/agent-memory/update",
                    JSONObject().put("agent", target).put("id", id).put("text", text)) }.getOrNull()
                setMemoryBusy(false)
                toast(if (d == null || d.has("error"))
                    "העריכה נכשלה: ${d?.optString("error", "אין חיבור לשרת")}" else "הזיכרון עודכן")
                if (settingsView == "memory" && target == memoryAgentId) loadMemories()
            }
        }
        sheet.findViewById<Button>(R.id.sheetMemoryEditCancelBtn).setOnClickListener { dialog.dismiss() }
        dialog.show()
    }
    private fun deleteMemoryConfirm(id: String, text: String) {
        val target = memoryAgentId
        val (dialog, sheet) = bottomSheet(R.layout.sheet_memory_delete)
        sheet.findViewById<TextView>(R.id.sheetMemoryDeleteText).text = text
        sheet.findViewById<Button>(R.id.sheetMemoryDeleteBtn).setOnClickListener {
            dialog.dismiss(); setMemoryBusy(true)
            scope.launch {
                val d = runCatching { api.post("/api/agent-memory/delete",
                    JSONObject().put("agent", target).put("id", id)) }.getOrNull()
                setMemoryBusy(false)
                toast(if (d == null || d.has("error"))
                    "המחיקה נכשלה: ${d?.optString("error", "אין חיבור לשרת")}" else "הזיכרון נמחק")
                if (settingsView == "memory" && target == memoryAgentId) loadMemories()
            }
        }
        sheet.findViewById<Button>(R.id.sheetMemoryDeleteCancelBtn).setOnClickListener { dialog.dismiss() }
        dialog.show()
    }
    // agents management
    private fun renderAgentList() {
        val box = findViewById<LinearLayout>(R.id.agentList) ?: return; box.removeAllViews()
        agentList().forEach { a ->
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
                setBackgroundResource(R.drawable.bg_surface); setPadding(28, 18, 28, 18)
                layoutParams = LinearLayout.LayoutParams(-1, -2).apply { setMargins(0, 0, 0, 8) } }
            val main = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; layoutParams = LinearLayout.LayoutParams(0, -2, 1f)
                setOnClickListener { selectAgent(a.optString("id")); closeSettings() } }
            main.addView(TextView(this).apply { text = (if (a.optString("id") == agentId) "✓ " else "") + a.optString("name")
                setTextColor(Color.parseColor("#F5F5F7")); textSize = 16f })
            main.addView(TextView(this).apply { text = permText(a); setTextColor(Color.parseColor("#8E8E93")); textSize = 13f })
            row.addView(main)
            row.addView(Button(this).apply { text = "עריכה"; setTextColor(Color.parseColor("#F5F5F7"))
                textSize = 13f; minHeight = 0; isAllCaps = false
                setPadding((14 * resources.displayMetrics.density).toInt(), 0, (14 * resources.displayMetrics.density).toInt(), 0)
                layoutParams = LinearLayout.LayoutParams(-2, (34 * resources.displayMetrics.density).toInt())
                setBackgroundResource(R.drawable.bg_surface2); setOnClickListener { editingAgentId = a.optString("id"); showSettings("agent-edit", "עריכת אג׳נט") } })
            box.addView(row)
        }
        if (agentList().isEmpty()) box.addView(mutText("אין אג׳נטים זמינים"))
    }
    private fun spinner(id: Int, items: List<String>): Spinner {
        val sp = findViewById<Spinner>(id)
        sp.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, items)
        return sp
    }
    private fun profileSpinner(id: Int) = spinner(id, listOf("כל הכלים", "קריאה בלבד"))
    private fun scopeSpinner(id: Int) = spinner(id, listOf("ארגז השיחה וה־workspace שלו", "כל עץ המערכת, חוץ מרגיש"))
    private fun syncScope(profileId: Int, scopeId: Int) {
        val p = findViewById<Spinner>(profileId); val s = findViewById<Spinner>(scopeId)
        fun apply() { val ro = p.selectedItemPosition == 1; s.isEnabled = ro; if (!ro) s.setSelection(0) }
        p.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(a: AdapterView<*>?, v: View?, pos: Int, id: Long) = apply()
            override fun onNothingSelected(a: AdapterView<*>?) {}
        }; apply()
    }
    private fun readTemperature(id: Int): Any? {
        val raw = findViewById<EditText>(id).text.toString().trim()
        if (raw.isEmpty()) return JSONObject.NULL
        val value = raw.toDoubleOrNull()
        return if (value != null && value in 0.0..2.0) value else null
    }
    private fun bindCreate() {
        profileSpinner(R.id.newProfile); scopeSpinner(R.id.newScope); syncScope(R.id.newProfile, R.id.newScope)
        val tpl = spinner(R.id.newTemplate, listOf("בלי תבנית, אישיות חופשית"))
        scope.launch {
            val d = runCatching { api.get("/api/agents/templates") }.getOrNull()
            templates = d?.optJSONArray("templates") ?: JSONArray()
            val names = mutableListOf("בלי תבנית, אישיות חופשית")
            for (i in 0 until templates.length()) names.add("תבנית: " + templates.getJSONObject(i).optString("name"))
            tpl.adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, names)
        }
        tpl.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(a: AdapterView<*>?, v: View?, pos: Int, id: Long) {
                if (pos == 0 || pos - 1 >= templates.length()) return
                val t = templates.getJSONObject(pos - 1)
                findViewById<EditText>(R.id.newPersonality).setText(t.optString("personality"))
                findViewById<CheckBox>(R.id.newRoot).isChecked = t.optBoolean("root_capable")
                findViewById<Spinner>(R.id.newProfile).setSelection(if (t.optString("tool_profile") == "readonly") 1 else 0)
                findViewById<Spinner>(R.id.newScope).setSelection(if (t.optString("read_scope") == "system") 1 else 0)
                findViewById<EditText>(R.id.newTemperature).setText(if (t.isNull("temperature")) "" else t.optDouble("temperature").toString())
                val name = findViewById<EditText>(R.id.newName); if (name.text.isBlank()) name.setText(t.optString("name"))
                val idInput = findViewById<EditText>(R.id.newId)
                if (idInput.text.isBlank() && agentById(t.optString("id")) == null) idInput.setText(t.optString("id"))
            }
            override fun onNothingSelected(a: AdapterView<*>?) {}
        }
        findViewById<Button>(R.id.createAgentBtn).setOnClickListener {
            val id = findViewById<EditText>(R.id.newId).text.toString().trim()
            val name = findViewById<EditText>(R.id.newName).text.toString().trim()
            if (id.isEmpty() || name.isEmpty()) { toast("צריך מזהה ושם לאג׳נט"); return@setOnClickListener }
            val temperature = readTemperature(R.id.newTemperature)
            if (temperature == null) { toast("Temperature חייב להיות בין 0 ל־2"); return@setOnClickListener }
            val pos = tpl.selectedItemPosition
            val body = JSONObject().put("id", id).put("name", name)
                .put("personality", findViewById<EditText>(R.id.newPersonality).text.toString())
                .put("root_capable", findViewById<CheckBox>(R.id.newRoot).isChecked)
                .put("tool_profile", if (findViewById<Spinner>(R.id.newProfile).selectedItemPosition == 1) "readonly" else "standard")
                .put("read_scope", if (findViewById<Spinner>(R.id.newScope).selectedItemPosition == 1) "system" else "sandbox")
                .put("temperature", temperature)
                .put("template", if (pos > 0 && pos - 1 < templates.length()) templates.getJSONObject(pos - 1).optString("id") else JSONObject.NULL)
            scope.launch {
                val d = runCatching { api.post("/api/agents/create", body) }.getOrNull()
                if (d?.optBoolean("created") == true) { toast("האג׳נט נוצר: $name"); refreshSettings(); delay(400); selectAgent(id); showSettings("agents", "ניהול אג׳נטים") }
                else toast("היצירה נכשלה: ${d?.optString("error", "שגיאה")}")
            }
        }
    }
    private fun bindEdit() {
        profileSpinner(R.id.editProfile); scopeSpinner(R.id.editScope); syncScope(R.id.editProfile, R.id.editScope)
        val list = agentList()
        val sel = spinner(R.id.editSelect, list.map { "${it.optString("name")} (${it.optString("id")})" })
        val target = editingAgentId.ifBlank { agentId }
        val idx = list.indexOfFirst { it.optString("id") == target }; if (idx >= 0) sel.setSelection(idx)
        sel.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(a: AdapterView<*>?, v: View?, pos: Int, id: Long) { loadEdit(list[pos].optString("id")) }
            override fun onNothingSelected(a: AdapterView<*>?) {}
        }
        if (list.isNotEmpty()) loadEdit(list[maxOf(0, idx)].optString("id"))
        findViewById<Button>(R.id.saveAgentBtn).setOnClickListener {
            val name = findViewById<EditText>(R.id.editName).text.toString().trim()
            if (name.isEmpty() || editingAgentId.isEmpty()) { toast("צריך שם לאג׳נט"); return@setOnClickListener }
            val temperature = readTemperature(R.id.editTemperature)
            if (temperature == null) { toast("Temperature חייב להיות בין 0 ל־2"); return@setOnClickListener }
            val body = JSONObject().put("id", editingAgentId).put("name", name)
                .put("personality", findViewById<EditText>(R.id.editPersonality).text.toString())
                .put("memory", findViewById<EditText>(R.id.editMemory).text.toString())
                .put("root_capable", findViewById<CheckBox>(R.id.editRoot).isChecked)
                .put("tool_profile", if (findViewById<Spinner>(R.id.editProfile).selectedItemPosition == 1) "readonly" else "standard")
                .put("read_scope", if (findViewById<Spinner>(R.id.editScope).selectedItemPosition == 1) "system" else "sandbox")
                .put("temperature", temperature)
            val wasActive = editingAgentId == agentId
            scope.launch {
                val d = runCatching { api.post("/api/agents/update", body) }.getOrNull()
                if (d?.optBoolean("updated") == true) { toast("האג׳נט נשמר: $name"); refreshSettings()
                    if (wasActive) { agentName = name; v<Button>(R.id.agentPickerBtn).text = "$name ▾"; resetContext("agent") }
                    showSettings("agents", "ניהול אג׳נטים") }
                else toast("השמירה נכשלה: ${d?.optString("error", "שגיאה")}")
            }
        }
        findViewById<Button>(R.id.deleteAgentBtn).setOnClickListener {
            val a = agentById(editingAgentId); val id = editingAgentId; val wasActive = id == agentId
            AlertDialog.Builder(this).setTitle("למחוק את ${a?.optString("name") ?: id}?")
                .setMessage("כל השיחות, ה־workspace והזיכרון שלו יימחקו")
                .setPositiveButton("מחק אג׳נט") { _, _ -> scope.launch {
                    val d = runCatching { api.post("/api/agents/delete", JSONObject().put("id", id)) }.getOrNull()
                    if (d?.optBoolean("deleted") == true) { toast("האג׳נט נמחק"); editingAgentId = ""; refreshSettings(); delay(400)
                        if (wasActive) loadHistory(); showSettings("agents", "ניהול אג׳נטים") }
                    else toast("המחיקה נכשלה: ${d?.optString("error", "שגיאה")}") } }
                .setNegativeButton("ביטול", null).show()
        }
    }
    private fun loadEdit(id: String) {
        editingAgentId = id
        scope.launch {
            val d = runCatching { api.get("/api/agents/detail?agent=" + ApiClient.enc(id)) }.getOrNull()
            val a = d?.optJSONObject("agent") ?: run { toast("טעינת האג׳נט לעריכה נכשלה"); return@launch }
            findViewById<EditText>(R.id.editName)?.setText(a.optString("name"))
            findViewById<EditText>(R.id.editPersonality)?.setText(a.optString("personality"))
            findViewById<EditText>(R.id.editMemory)?.setText(a.optString("memory"))
            findViewById<CheckBox>(R.id.editRoot)?.isChecked = a.optBoolean("root_capable")
            findViewById<Spinner>(R.id.editProfile)?.setSelection(if (a.optString("tool_profile") == "readonly") 1 else 0)
            findViewById<Spinner>(R.id.editScope)?.setSelection(if (a.optString("read_scope") == "system") 1 else 0)
            findViewById<EditText>(R.id.editTemperature)?.setText(if (a.isNull("temperature")) "" else a.optDouble("temperature").toString())
            val protectedAgent = a.optBoolean("default") || agentList().size <= 1
            findViewById<Button>(R.id.deleteAgentBtn)?.isEnabled = !protectedAgent
            findViewById<TextView>(R.id.deleteAgentNote)?.text = when {
                a.optBoolean("default") -> "אג׳נט ברירת המחדל מוגן ממחיקה"
                agentList().size <= 1 -> "האג׳נט האחרון מוגן ממחיקה"
                else -> "מוחק שיחות, workspace וזיכרון" }
        }
    }
}
