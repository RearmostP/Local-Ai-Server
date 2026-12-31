package dev.privateai.app
import dev.tsnetandroid.TsnetClient
import kotlinx.coroutines.flow.Flow
import org.json.JSONObject
import java.net.URLEncoder
/** Direct API over embedded tsnet. CSRF token is read from index meta, same as web. */
class ApiClient(private val client: TsnetClient) {
    private var csrf = ""
    suspend fun ensureCsrf(): Boolean {
        if (csrf.isNotEmpty()) return true
        val r = client.request("GET", "$UPSTREAM/", timeoutSec = 30)
        if (r.status !in 200..299) return false
        csrf = Regex("""name="csrf-token"\s+content="([^"]+)"""").find(r.body)?.groupValues?.get(1).orEmpty()
        return csrf.isNotEmpty()
    }
    suspend fun get(path: String): JSONObject {
        val r = client.request("GET", UPSTREAM + path, timeoutSec = 30)
        val o = runCatching { JSONObject(r.body) }.getOrElse { JSONObject() }
        if (r.status !in 200..299 && !o.has("error")) o.put("error", "HTTP ${r.status}")
        return o
    }
    suspend fun post(path: String, body: JSONObject = JSONObject(), timeoutSec: Int = 120): JSONObject {
        ensureCsrf()
        val r = client.request("POST", UPSTREAM + path,
            mapOf("Content-Type" to "application/json", "X-CSRF-Token" to csrf),
            body.toString(), timeoutSec)
        if (r.status == 403) { csrf = ""; ensureCsrf()
            val r2 = client.request("POST", UPSTREAM + path,
                mapOf("Content-Type" to "application/json", "X-CSRF-Token" to csrf), body.toString(), timeoutSec)
            return parse(r2.status, r2.body)
        }
        return parse(r.status, r.body)
    }
    private fun parse(status: Int, body: String): JSONObject {
        val o = runCatching { JSONObject(body) }.getOrElse { JSONObject() }
        if (status !in 200..299 && !o.has("error")) o.put("error", "HTTP $status")
        return o
    }
    suspend fun streamChat(body: JSONObject): Flow<String> {
        ensureCsrf()
        return client.stream("POST", "$UPSTREAM/api/chat",
            mapOf("Content-Type" to "application/json", "X-CSRF-Token" to csrf, "Accept" to "text/event-stream"),
            body.toString())
    }
    companion object {
        const val UPSTREAM = "https://local-ai-server.example.ts.net:10443"
        fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")
    }
}
