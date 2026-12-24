package app.laxmana

import android.Manifest
import android.content.Intent
import android.hardware.biometrics.BiometricManager.Authenticators
import android.hardware.biometrics.BiometricPrompt
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import kotlin.concurrent.thread

class MainActivity : ComponentActivity() {
    private var link by mutableStateOf<PairLink?>(null)
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (Hub.account.value == null) Hub.account.value = AccountStore(this).load()
        if (savedInstanceState == null) link = PairLink.parse(intent?.data)
        if (Build.VERSION.SDK_INT >= 33) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            MaterialTheme(if (isSystemInDarkTheme()) darkColorScheme() else lightColorScheme()) {
                Surface(Modifier.fillMaxSize()) {
                    Box(Modifier.safeDrawingPadding().imePadding().padding(16.dp)) {
                        val account by Hub.account.collectAsState()
                        val pending = link
                        when {
                            pending != null -> ConfirmPairing(pending)
                            account == null -> PairHelp()
                            else -> Chat()
                        }
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        PairLink.parse(intent.data)?.let { link = it }
    }

    override fun onStart() {
        super.onStart()
        if (Hub.account.value != null) startForegroundService(Intent(this, LinkService::class.java))
    }

    /** Runs network work off the main thread and shows any error in the chat. */
    private fun send(method: String, path: String, body: JSONObject? = null, onDone: () -> Unit = {}) {
        val api = Hub.api() ?: return
        thread {
            try {
                api.call(method, path, body)
                runOnUiThread(onDone)
            } catch (e: Exception) {
                Hub.note(e.message ?: "Could not reach the laptop")
            }
        }
    }

    private fun answer(a: Approval, approve: Boolean) =
        send("POST", "/api/approvals/${a.id}", JSONObject().put("digest", a.digest).put("approve", approve))

    /** Allowing needs your fingerprint, face or phone PIN. */
    private fun confirmAndAllow(a: Approval) {
        BiometricPrompt.Builder(this).setTitle("Allow ${a.tool}?")
            .setAllowedAuthenticators(Authenticators.BIOMETRIC_STRONG or Authenticators.DEVICE_CREDENTIAL)
            .build()
            .authenticate(CancellationSignal(), mainExecutor, object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) = answer(a, true)
                override fun onAuthenticationError(code: Int, message: CharSequence) = Hub.note("Not allowed: $message")
            })
    }

    private fun unpair() {
        stopService(Intent(this, LinkService::class.java))
        AccountStore(this).clear()
        Hub.reset()
    }

    @Composable
    private fun PairHelp() {
        var text by remember { mutableStateOf("") }
        var bad by remember { mutableStateOf(false) }
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("Pair with your laptop", style = MaterialTheme.typography.headlineSmall)
            Text("On the laptop, open Laxmana and choose Pair phone. Then scan the QR code with this phone's camera, or paste the link here.")
            OutlinedTextField(text, { text = it; bad = false }, Modifier.fillMaxWidth(), label = { Text("Pairing link") },
                isError = bad, supportingText = { if (bad) Text("That isn't a Laxmana pairing link") })
            Button(onClick = { link = PairLink.parse(Uri.parse(text.trim())); bad = link == null }) { Text("Continue") }
        }
    }

    @Composable
    private fun ConfirmPairing(p: PairLink) {
        var message by remember(p) { mutableStateOf("") }
        var busy by remember(p) { mutableStateOf(false) }
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("Pair with this laptop?", style = MaterialTheme.typography.headlineSmall)
            Text(p.url)
            Text("Only continue if you just scanned the code from your own laptop.")
            if (message.isNotEmpty()) Text(message, color = MaterialTheme.colorScheme.error)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedButton(onClick = { link = null }, enabled = !busy) { Text("Cancel") }
                Button(enabled = !busy, onClick = {
                    busy = true
                    thread {
                        try {
                            val body = JSONObject().put("code", p.code).put("name", Build.MODEL.take(60).ifEmpty { "Phone" })
                            val reply = Api(p.url, p.fingerprint, null).call("POST", "/api/pair", body)
                            val account = Account(p.url, p.fingerprint, JSONObject(reply).getString("token"))
                            runOnUiThread {
                                stopService(Intent(this@MainActivity, LinkService::class.java))
                                AccountStore(this@MainActivity).save(account)
                                Hub.reset()
                                Hub.account.value = account
                                link = null
                                startForegroundService(Intent(this@MainActivity, LinkService::class.java))
                            }
                        } catch (e: Exception) {
                            runOnUiThread { message = e.message ?: "Pairing failed"; busy = false }
                        }
                    }
                }) { Text("Pair") }
            }
        }
    }

    @Composable
    private fun Chat() {
        val status by Hub.status.collectAsState()
        val messages by Hub.messages.collectAsState()
        val approvals by Hub.approvals.collectAsState()
        val list = rememberLazyListState()
        var text by remember { mutableStateOf("") }
        LaunchedEffect(messages.size) { if (messages.isNotEmpty()) list.animateScrollToItem(messages.lastIndex) }

        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(status, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                TextButton(onClick = { send("POST", "/api/sessions/${Hub.SESSION}/stop") }) { Text("Stop") }
                TextButton(onClick = ::unpair) { Text("Unpair") }
            }
            LazyColumn(Modifier.weight(1f).fillMaxWidth(), list, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items(messages) { Bubble(it) }
            }
            approvals.firstOrNull()?.let { ApprovalCard(it, approvals.size) }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(text, { text = it }, Modifier.weight(1f), placeholder = { Text("Message Laxmana") }, maxLines = 5)
                Button(enabled = text.isNotBlank(), onClick = {
                    val body = JSONObject().put("session_id", Hub.SESSION).put("text", text.trim())
                    send("POST", "/api/chat", body) { text = "" }
                }) { Text("Send") }
            }
        }
    }

    @Composable
    private fun Bubble(m: Message) {
        if (m.role == "note") {
            Text(m.text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            return
        }
        val mine = m.role == "user"
        Box(Modifier.fillMaxWidth(), if (mine) Alignment.CenterEnd else Alignment.CenterStart) {
            Surface(
                color = if (mine) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceVariant,
                shape = MaterialTheme.shapes.medium,
            ) { SelectionContainer { Text(m.text, Modifier.padding(12.dp)) } }
        }
    }

    @Composable
    private fun ApprovalCard(a: Approval, waiting: Int) {
        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.tertiaryContainer)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Allow ${a.tool}?" + if (waiting > 1) " (1 of $waiting)" else "", style = MaterialTheme.typography.titleMedium)
                Column(Modifier.heightIn(max = 260.dp).verticalScroll(rememberScrollState())) {
                    a.args.forEach { (name, value) ->
                        Text(name, style = MaterialTheme.typography.labelMedium)
                        Text(value, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodyMedium)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    OutlinedButton(onClick = { answer(a, false) }) { Text("Deny") }
                    Button(onClick = { confirmAndAllow(a) }) { Text("Allow once") }
                }
            }
        }
    }
}
