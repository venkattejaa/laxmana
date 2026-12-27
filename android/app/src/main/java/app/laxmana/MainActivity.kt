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
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date
import kotlin.concurrent.thread

class MainActivity : ComponentActivity() {
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT)) // the header is always dark
        if (Hub.account.value == null) Hub.account.value = AccountStore(this).load()
        if (savedInstanceState == null) Hub.link.value = PairLink.parse(intent?.data)
        if (Build.VERSION.SDK_INT >= 33) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            Look {
                Surface(Modifier.fillMaxSize()) {
                    val account by Hub.account.collectAsState()
                    val link by Hub.link.collectAsState()
                    val pending = link
                    Column {
                        Header(chatting = pending == null && account != null)
                        Box(Modifier.weight(1f).windowInsetsPadding(WindowInsets.safeDrawing.only(
                            WindowInsetsSides.Horizontal + WindowInsetsSides.Bottom)).padding(16.dp, 12.dp)) {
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
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        PairLink.parse(intent.data)?.let { Hub.link.value = it }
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
                Hub.note(inWords(e))
            }
        }
    }

    private fun answer(a: Approval, approve: Boolean) =
        send("POST", "/api/approvals/${a.id}", JSONObject().put("digest", a.digest).put("approve", approve))

    /** Allowing needs your fingerprint, face or phone PIN. */
    private fun confirmAndAllow(a: Approval) {
        BiometricPrompt.Builder(this).setTitle("Let Laxmana ${words(a.tool)}?")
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
    private fun Header(chatting: Boolean) {
        val status by Hub.status.collectAsState()
        val online by Hub.online.collectAsState()
        val busy by Hub.busy.collectAsState()
        val messages by Hub.messages.collectAsState()
        val approvals by Hub.approvals.collectAsState()
        val draft by Hub.draft.collectAsState()
        val step = messages.lastOrNull { it.role == "step" && it.state == "running" }
        val (doing, says) = when {
            !chatting -> Doing.OFFLINE to "Not paired yet"
            !online -> Doing.OFFLINE to status
            approvals.isNotEmpty() -> Doing.WAITING to "Waiting for your answer"
            step != null -> Doing.WORKING to "Working: ${step.text}"
            draft.isNotEmpty() -> Doing.THINKING to "Answering"
            busy -> Doing.THINKING to "Thinking"
            else -> Doing.READY to "Ready"
        }
        var menu by remember { mutableStateOf(false) }
        var reminders by remember { mutableStateOf(false) }
        var unpairing by remember { mutableStateOf(false) }
        val plain = ButtonDefaults.textButtonColors(contentColor = SideText)
        Row(Modifier.fillMaxWidth().background(Side)
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal + WindowInsetsSides.Top))
            .padding(start = 16.dp, end = 4.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Ring(doing, Modifier.size(52.dp))
            Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
                Text("Laxmana", color = SideText, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                Text(says, color = when (doing) { Doing.WAITING -> Amber; Doing.OFFLINE -> Grey; else -> Light },
                    style = MaterialTheme.typography.bodyMedium)
            }
            if (chatting) {
                TextButton(onClick = { send("POST", "/api/sessions/${Hub.SESSION}/stop") }, colors = plain) { Text("Stop") }
                Box {
                    TextButton(onClick = { menu = true }, colors = plain) { Text("Menu") }
                    DropdownMenu(menu, { menu = false }) {
                        DropdownMenuItem({ Text("Reminders") }, { menu = false; reminders = true })
                        DropdownMenuItem({ Text("Unpair this phone") }, { menu = false; unpairing = true })
                    }
                }
            }
        }
        if (reminders) Reminders { reminders = false }
        if (unpairing) AlertDialog(
            onDismissRequest = { unpairing = false },
            title = { Text("Unpair this phone?") },
            text = { Text("To use it again you will need to scan a new code on the laptop.") },
            dismissButton = { TextButton(onClick = { unpairing = false }) { Text("Keep it") } },
            confirmButton = { TextButton(onClick = { unpairing = false; unpair() }) { Text("Unpair") } })
    }

    private data class Reminder(val id: Int, val due: Long, val text: String)

    @Composable
    private fun Reminders(close: () -> Unit) {
        var list by remember { mutableStateOf<List<Reminder>?>(null) }
        var problem by remember { mutableStateOf("") }
        fun load(remove: Int? = null) {
            val api = Hub.api() ?: return
            thread {
                try {
                    if (remove != null) api.call("DELETE", "/api/reminders/$remove")
                    val found = JSONArray(api.call("GET", "/api/reminders"))
                    val next = List(found.length()) { i -> found.getJSONObject(i).let {
                        Reminder(it.getInt("id"), (it.getDouble("due") * 1000).toLong(), it.getString("message")) } }
                    runOnUiThread { list = next; problem = "" }
                } catch (e: Exception) {
                    runOnUiThread { problem = inWords(e) }
                }
            }
        }
        LaunchedEffect(Unit) { load() }
        val time = remember { DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT) }
        AlertDialog(onDismissRequest = close, title = { Text("Reminders") },
            confirmButton = { TextButton(onClick = close) { Text("Close") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    if (problem.isNotEmpty()) Text(problem, color = MaterialTheme.colorScheme.error)
                    else if (list == null) Text("Loading…")
                    else if (list!!.isEmpty()) Text("Nothing waiting. Ask for one, such as \"remind me tomorrow at 9 to call home\".")
                    list?.forEach { r ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f).padding(vertical = 6.dp)) {
                                Text(r.text)
                                Text(time.format(Date(r.due)), style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            TextButton(onClick = { load(r.id) }) { Text("Cancel") }
                        }
                    }
                }
            })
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
            Button(onClick = { Hub.link.value = PairLink.parse(Uri.parse(text.trim())); bad = Hub.link.value == null }) { Text("Continue") }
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
                OutlinedButton(onClick = { Hub.link.value = null }, enabled = !busy) { Text("Cancel") }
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
                                Hub.link.value = null
                                startForegroundService(Intent(this@MainActivity, LinkService::class.java))
                            }
                        } catch (e: Exception) {
                            runOnUiThread { message = inWords(e); busy = false }
                        }
                    }
                }) { Text("Pair") }
            }
        }
    }

    private suspend fun toEnd(list: LazyListState) {
        val last = list.layoutInfo.totalItemsCount - 1
        if (list.layoutInfo.visibleItemsInfo.lastOrNull()?.index != last) list.scrollToItem(last)
        list.scrollBy(1_000_000f) // the last message can be taller than the screen
    }

    @Composable
    private fun Chat() {
        val messages by Hub.messages.collectAsState()
        val approvals by Hub.approvals.collectAsState()
        val draft by Hub.draft.collectAsState()
        val list = rememberLazyListState()
        var text by rememberSaveable { mutableStateOf("") }
        // On a small phone, the keyboard leaves no room for a request and its buttons. What was typed stays.
        val focus = LocalFocusManager.current
        val waiting = approvals.firstOrNull()?.id
        LaunchedEffect(waiting) { if (waiting != null) focus.clearFocus() }
        // Stays at the end when something new comes, or when the keyboard or a request takes room from the chat.
        // Never pulls someone away from what they are reading.
        var follow by remember { mutableStateOf(true) }
        LaunchedEffect(messages.size) { if (messages.lastOrNull()?.role == "user") follow = true }
        LaunchedEffect(list) {
            var moved = false
            snapshotFlow { Triple(list.isScrollInProgress, list.layoutInfo, follow) }.collect { (moving, _, _) ->
                if (moving) moved = true
                else if (moved) { moved = false; follow = !list.canScrollForward }
                else if (follow && list.canScrollForward) toEnd(list)
            }
        }

        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                LazyColumn(Modifier.weight(1f).fillMaxWidth(), list, verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (messages.isEmpty()) item { Hello() }
                    items(messages) { Bubble(it) }
                    if (draft.isNotEmpty()) item {
                        // A code block is shown as code before it is closed.
                        Bubble(Message("assistant", if (draft.split("```").size % 2 == 0) "$draft\n```" else draft))
                    }
                }
                approvals.firstOrNull()?.let { ApprovalCard(it, approvals.size) }
            }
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
    private fun Hello() = Column(Modifier.padding(vertical = 24.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("What should I do?", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
        Text("I work on your laptop. I can read your documents on my own, and I ask you here before I change files, use apps or visit web pages.",
            color = MaterialTheme.colorScheme.onSurfaceVariant)
    }

    @Composable
    private fun Bubble(m: Message) {
        val quiet = MaterialTheme.colorScheme.onSurfaceVariant
        when (m.role) {
            "note" -> Text(m.text, style = MaterialTheme.typography.bodySmall, color = quiet)
            "step" -> Text(when (m.state) { "running" -> "○  "; "done" -> "●  "; else -> "×  " } + m.text +
                if (m.state == "failed" || m.state == "stopped") " (${m.state})" else "",
                style = MaterialTheme.typography.bodySmall,
                color = if (m.state == "failed") MaterialTheme.colorScheme.error else quiet)
            "user" -> Box(Modifier.fillMaxWidth().padding(start = 48.dp), Alignment.CenterEnd) {
                Surface(color = MaterialTheme.colorScheme.surfaceVariant, contentColor = MaterialTheme.colorScheme.onSurface,
                    shape = MaterialTheme.shapes.large) { SelectionContainer { Text(m.text, Modifier.padding(16.dp, 10.dp)) } }
            }
            else -> SelectionContainer { Text(remember(m.text) { rich(m.text) }) }
        }
    }

    /** Lines keep their + and -, so colour is never the only difference. */
    private fun changes(text: String, added: Color, removed: Color) = buildAnnotatedString {
        text.trimEnd('\n').split("\n").forEachIndexed { i, line ->
            if (i > 0) append("\n")
            val color = when (line.firstOrNull()) { '+' -> added; '-' -> removed; else -> Color.Unspecified }
            withStyle(SpanStyle(color = color)) { append(line) }
        }
    }

    @Composable
    private fun ApprovalCard(a: Approval, waiting: Int) {
        val colors = MaterialTheme.colorScheme
        var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
        LaunchedEffect(a.id) { while (true) { now = System.currentTimeMillis(); delay(1000) } }
        val left = (a.expires - now / 1000.0).toInt()
        Card(colors = CardDefaults.cardColors(containerColor = colors.surface), border = BorderStroke(2.dp, colors.tertiary)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Let Laxmana ${words(a.tool)}?" + if (waiting > 1) " (1 of $waiting)" else "",
                    style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, color = colors.tertiary)
                // The buttons get their room first, so a long command can't push them off a small screen.
                Column(Modifier.weight(1f, fill = false).heightIn(max = 260.dp).verticalScroll(rememberScrollState())) {
                    a.args.forEach { (name, value) ->
                        Text(name, style = MaterialTheme.typography.labelMedium)
                        val shown = if (name == "changes") changes(value, colors.primary, colors.tertiary) else buildAnnotatedString { append(value) }
                        Surface(Modifier.fillMaxWidth().padding(top = 4.dp, bottom = 8.dp), color = colors.surfaceVariant,
                            contentColor = colors.onSurface, shape = MaterialTheme.shapes.small) {
                            Text(shown, Modifier.padding(10.dp), fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(onClick = { answer(a, false) }) { Text("Deny") }
                    Button(onClick = { confirmAndAllow(a) }) { Text("Allow once") }
                    // Hidden if the two clocks clearly disagree.
                    if (left in 0..600) Text("%d:%02d left".format(left / 60, left % 60), style = MaterialTheme.typography.bodySmall,
                        color = colors.onSurfaceVariant)
                }
            }
        }
    }
}
