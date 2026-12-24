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

data class Account(val url: String, val fingerprint: String, val token: String)

/** What the pairing QR code holds. */
data class PairLink(val url: String, val code: String, val fingerprint: String) {
    companion object {
        fun parse(uri: Uri?): PairLink? {
            if (uri == null || uri.scheme != "laxmana" || uri.host != "pair") return null
            val url = uri.getQueryParameter("u") ?: return null
            val code = uri.getQueryParameter("c") ?: return null
            val print = uri.getQueryParameter("f")?.lowercase() ?: return null
            if (!Regex("https://[0-9.]+:[0-9]+").matches(url)) return null
            if (!Regex("[0-9a-f]{64}").matches(print)) return null
            return PairLink(url, code, print)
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
        val json = JSONObject().put("url", a.url).put("fingerprint", a.fingerprint).put("token", a.token)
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
            Account(json.getString("url"), json.getString("fingerprint"), json.getString("token"))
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
