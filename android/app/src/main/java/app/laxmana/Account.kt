package app.laxmana

import android.content.Context
import android.net.Uri
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** name is what the laptop is called on its own network, such as my-laptop.local. It is empty if that is not known. */
data class Account(val url: String, val fingerprint: String, val token: String, val name: String = "") {
    /** The ways to reach the laptop. Its name still works when it has got another address, if the network can look up names. */
    val places get() = if (name.isEmpty()) listOf(url) else listOf(url, "https://$name:${url.substringAfterLast(':')}")
}

/** What the pairing QR code holds. */
data class PairLink(val url: String, val code: String, val fingerprint: String, val name: String = "") {
    companion object {
        fun parse(uri: Uri?): PairLink? {
            if (uri == null || uri.scheme != "laxmana" || uri.host != "pair") return null
            val url = uri.getQueryParameter("u") ?: return null
            val code = uri.getQueryParameter("c") ?: return null
            val print = uri.getQueryParameter("f")?.lowercase() ?: return null
            if (!Regex("https://[0-9.]+:[0-9]+").matches(url)) return null
            if (!Regex("[0-9a-f]{64}").matches(print)) return null
            val name = uri.getQueryParameter("n").orEmpty()
            return PairLink(url, code, print, if (Regex("[a-z0-9-]{1,63}\\.local").matches(name)) name else "")
        }
    }
}

/** Keeps the account encrypted with a key that never leaves the phone's Keystore. */
class AccountStore(context: Context) {
    private val prefs = context.getSharedPreferences("account", Context.MODE_PRIVATE)

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(
                KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build()
            )
        }.generateKey()
    }

    fun save(a: Account) {
        val json = JSONObject().put("url", a.url).put("fingerprint", a.fingerprint).put("token", a.token).put("name", a.name)
        val cipher = Cipher.getInstance(MODE).apply { init(Cipher.ENCRYPT_MODE, key()) }
        val sealed = cipher.iv + cipher.doFinal(json.toString().toByteArray())
        prefs.edit().putString("sealed", Base64.encodeToString(sealed, Base64.NO_WRAP)).apply()
    }

    fun load(): Account? = try {
        prefs.getString("sealed", null)?.let { text ->
            val sealed = Base64.decode(text, Base64.NO_WRAP)
            val cipher = Cipher.getInstance(MODE)
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed, 0, IV))
            val json = JSONObject(String(cipher.doFinal(sealed, IV, sealed.size - IV)))
            Account(json.getString("url"), json.getString("fingerprint"), json.getString("token"), json.optString("name"))
        }
    } catch (e: Exception) {
        null // key lost or data damaged: pair again
    }

    fun clear() = prefs.edit().clear().apply()

    private companion object {
        const val ALIAS = "laxmana-account"
        const val MODE = "AES/GCM/NoPadding"
        const val IV = 12
    }
}
