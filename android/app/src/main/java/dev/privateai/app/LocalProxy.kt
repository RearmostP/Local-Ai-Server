package dev.privateai.app

import dev.tsnetandroid.TsnetClient
import kotlinx.coroutines.runBlocking
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.Executors

/**
 * Why a local proxy: WebView cannot dial through the embedded tsnet node
 * (its network stack is the device's), and shouldInterceptRequest cannot
 * see POST bodies, so chat would break. Instead the WebView loads
 * http://127.0.0.1:<port>/ and this proxy forwards every request —
 * method, headers and body — through TsnetClient to the real HTTPS
 * interface on the tailnet. Nothing leaves the app except through tsnet.
 *
 * The upstream response body comes back as text from the bridge, which is
 * fine for this interface (HTML/CSS/JS/JSON). Content-Type is guessed
 * from the path, status is preserved.
 */
class LocalProxy(
    private val client: TsnetClient,
    private val upstream: String,
) {
    private val executor = Executors.newCachedThreadPool()
    @Volatile private var server: ServerSocket? = null

    val port: Int get() = server?.localPort ?: 0

    fun start(): Int {
        if (server != null) return port
        val socket = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))
        server = socket
        executor.execute {
            while (!socket.isClosed) {
                val connection = runCatching { socket.accept() }.getOrNull() ?: break
                executor.execute { handle(connection) }
            }
        }
        return socket.localPort
    }

    fun stop() {
        runCatching { server?.close() }
        server = null
    }

    private fun handle(connection: Socket) {
        connection.use { socket ->
            socket.soTimeout = 30_000
            val input = BufferedInputStream(socket.getInputStream())
            val output = socket.getOutputStream()
            val requestLine = readLine(input) ?: return
            val parts = requestLine.split(" ")
            if (parts.size < 2) return
            val method = parts[0]
            val path = parts[1]

            val headers = linkedMapOf<String, String>()
            while (true) {
                val line = readLine(input) ?: break
                if (line.isEmpty()) break
                val colon = line.indexOf(':')
                if (colon > 0) {
                    headers[line.substring(0, colon).trim().lowercase()] =
                        line.substring(colon + 1).trim()
                }
            }

            val body = readBody(input, headers)
            val forwardHeaders = headers.filterKeys { it !in HOP_HEADERS }

            val result = runCatching {
                runBlocking {
                    client.requestBytes(
                        method = method,
                        url = upstream + path,
                        headers = forwardHeaders,
                        body = body,
                        // Chat generation can take minutes; stop is a
                        // separate request, so a long timeout is right.
                        timeoutSec = 900,
                    )
                }
            }.getOrNull()

            val status: Int
            val payload: ByteArray
            if (result == null || result.status == 0) {
                status = 502
                payload = ("שגיאת חיבור לשרת: " +
                    (result?.error ?: "unknown")).toByteArray(Charsets.UTF_8)
            } else {
                status = result.status
                payload = result.body.toByteArray(Charsets.UTF_8)
            }

            val head = buildString {
                append("HTTP/1.1 $status ${reason(status)}\r\n")
                append("Content-Type: ${contentType(path, payload)}\r\n")
                append("Content-Length: ${payload.size}\r\n")
                append("Cache-Control: no-store\r\n")
                append("Connection: close\r\n\r\n")
            }
            output.write(head.toByteArray(Charsets.US_ASCII))
            if (method != "HEAD") output.write(payload)
            output.flush()
        }
    }

    private fun readBody(
        input: BufferedInputStream,
        headers: Map<String, String>,
    ): ByteArray {
        val length = headers["content-length"]?.toIntOrNull()
        if (length != null && length > 0) {
            val buffer = ByteArray(length)
            var read = 0
            while (read < length) {
                val chunk = input.read(buffer, read, length - read)
                if (chunk < 0) break
                read += chunk
            }
            return buffer.copyOf(read)
        }
        if (headers["transfer-encoding"]?.contains("chunked") == true) {
            val out = ByteArrayOutputStream()
            while (true) {
                val sizeLine = readLine(input) ?: break
                val size = sizeLine.trim().substringBefore(';')
                    .toIntOrNull(16) ?: break
                if (size == 0) {
                    // Trailer lines end with an empty line.
                    while (true) {
                        val trailer = readLine(input)
                        if (trailer.isNullOrEmpty()) break
                    }
                    break
                }
                val buffer = ByteArray(size)
                var read = 0
                while (read < size) {
                    val chunk = input.read(buffer, read, size - read)
                    if (chunk < 0) break
                    read += chunk
                }
                out.write(buffer, 0, read)
                readLine(input) // CRLF after the chunk
            }
            return out.toByteArray()
        }
        return ByteArray(0)
    }

    private fun readLine(input: BufferedInputStream): String? {
        val out = ByteArrayOutputStream()
        var previous = -1
        while (true) {
            val byte = input.read()
            if (byte < 0) return if (out.size() == 0) null else out.toString("UTF-8")
            if (byte == '\n'.code && previous == '\r'.code) {
                val bytes = out.toByteArray()
                return String(bytes, 0, bytes.size - 1, Charsets.UTF_8)
            }
            out.write(byte)
            previous = byte
        }
    }

    private fun contentType(path: String, payload: ByteArray): String {
        val clean = path.substringBefore('?').lowercase()
        return when {
            clean.endsWith(".html") || clean == "/" ->
                "text/html; charset=utf-8"
            clean.endsWith(".css") -> "text/css; charset=utf-8"
            clean.endsWith(".js") -> "text/javascript; charset=utf-8"
            clean.endsWith(".json") || clean.startsWith("/api/") ->
                "application/json; charset=utf-8"
            clean.endsWith(".svg") -> "image/svg+xml"
            clean.endsWith(".png") -> "image/png"
            clean.endsWith(".jpg") || clean.endsWith(".jpeg") -> "image/jpeg"
            payload.firstOrNull() == '{'.code.toByte() ->
                "application/json; charset=utf-8"
            else -> "text/html; charset=utf-8"
        }
    }

    private fun reason(status: Int): String = when (status) {
        200 -> "OK"; 201 -> "Created"; 204 -> "No Content"
        400 -> "Bad Request"; 401 -> "Unauthorized"; 403 -> "Forbidden"
        404 -> "Not Found"; 409 -> "Conflict"; 500 -> "Internal Server Error"
        502 -> "Bad Gateway"; 504 -> "Gateway Timeout"
        else -> "Status"
    }

    private companion object {
        val HOP_HEADERS = setOf(
            "host", "connection", "content-length", "transfer-encoding",
            "accept-encoding", "keep-alive", "proxy-connection",
        )
    }
}
