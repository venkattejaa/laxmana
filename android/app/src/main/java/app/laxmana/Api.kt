package app.laxmana

import android.annotation.SuppressLint
import org.json.JSONObject
import java.io.IOException
import java.net.URL
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

class ApiError(val status: Int, message: String) : IOException(message)

/** What went wrong, in words that help. Android's own messages name Java classes and ports. */
fun inWords(e: Throwable): String {
    val certificate = generateSequence(e) { it.cause }.filterIsInstance<CertificateException>().lastOrNull()
    return when {
        e is ApiError -> e.message ?: "Error ${e.status}"
        certificate != null -> certificate.message ?: "This is not the laptop you paired with"
        e is IOException -> "Can't reach the laptop. Is Laxmana running there, and are both on the same Wi-Fi? " +
            "If so, the laptop's firewall may be blocking it."
        else -> "Something went wrong: ${e.message}"
    }
}

/** Talks only to the laptop whose exact certificate was in the QR code. All calls block. */
class Api(private val url: String, fingerprint: String, private val token: String?) {

    @SuppressLint("CustomX509TrustManager")
    private class Pinned(private val fingerprint: String) : X509TrustManager {
        override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
            val seen = MessageDigest.getInstance("SHA-256").digest(chain[0].encoded)
                .joinToString("") { "%02x".format(it) }
            if (seen != fingerprint) throw CertificateException("This is not the laptop you paired with")
        }

        override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) =
            throw CertificateException("not used")

        override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
    }

    private val sockets = SSLContext.getInstance("TLS")
        .apply { init(null, arrayOf(Pinned(fingerprint)), null) }.socketFactory

    private fun open(method: String, path: String, readTimeout: Int): HttpsURLConnection =
        (URL(url + path).openConnection() as HttpsURLConnection).apply {
            sslSocketFactory = sockets
            // Safe only because the exact certificate is checked above.
            setHostnameVerifier { _, _ -> true }
            requestMethod = method
            instanceFollowRedirects = false
            connectTimeout = 10_000
            this.readTimeout = readTimeout
            token?.let { setRequestProperty("Authorization", "Bearer $it") }
        }

    private fun check(c: HttpsURLConnection) {
        val status = c.responseCode
        if (status in 200..299) return
        val body = c.errorStream?.bufferedReader()?.use { it.readText() }.orEmpty()
        val detail = runCatching { JSONObject(body).getString("detail") }.getOrDefault("Error $status")
        throw ApiError(status, detail)
    }

    fun raw(method: String, path: String, body: ByteArray? = null, type: String = "application/json", readTimeout: Int = 20_000): ByteArray {
        val c = open(method, path, readTimeout)
        try {
            if (body != null) {
                c.doOutput = true
                c.setRequestProperty("Content-Type", type)
                c.setFixedLengthStreamingMode(body.size)
                c.outputStream.use { it.write(body) }
            }
            check(c)
            return c.inputStream.use { it.readBytes() }
        } finally {
            c.disconnect()
        }
    }

    fun call(method: String, path: String, body: JSONObject? = null) = String(raw(method, path, body?.toString()?.toByteArray()))

    /** Reads live events until the link drops. The laptop sends a ping every 15 seconds. */
    fun events(onOpen: (HttpsURLConnection) -> Unit, onReady: () -> Unit, onEvent: (JSONObject) -> Unit) {
        val c = open("GET", "/api/events?drafts=1", 40_000)
        onOpen(c)
        try {
            check(c)
            c.inputStream.bufferedReader().use { reader ->
                while (true) {
                    val line = reader.readLine() ?: return
                    if (line == "event: ready") onReady()
                    else if (line.startsWith("data: {\"")) onEvent(JSONObject(line.substring(6)))
                }
            }
        } finally {
            c.disconnect()
        }
    }
}
