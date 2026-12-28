package app.laxmana

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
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
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.FileProvider
import androidx.core.content.IntentCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date
import kotlin.concurrent.thread

class MainActivity : ComponentActivity() {
    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
    private val askMicrophone = registerForActivityResult(ActivityResultContracts.RequestPermission()) { yes ->
        if (yes) listen() else Hub.note("Android's settings can allow Laxmana to use the microphone.")
    }
    private val pick = registerForActivityResult(ActivityResultContracts.PickMultipleVisualMedia(Pictures.MOST)) {
        if (it.isNotEmpty()) Pictures.add(this, it)
    }
    private val camera = registerForActivityResult(ActivityResultContracts.TakePicture()) { if (it) Pictures.add(this, listOf(photo())) }
    private val voicePanel = mutableStateOf(false)

    private fun photo(): Uri = FileProvider.getUriForFile(this, "$packageName.photos", Pictures.photo(this))

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT)) // the header is always dark
        if (Hub.account.value == null) Hub.account.value = AccountStore(this).load()
        Voice.start(this)
        Themes.start(this)
        if (savedInstanceState == null) { Hub.link.value = PairLink.parse(intent?.data); shared(intent) }
        if (Build.VERSION.SDK_INT >= 33) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            Look {
                val dark = LocalTheme.current.dark
                LaunchedEffect(dark) { // the buttons of Android at the bottom fit the theme, not the system
                    val clear = android.graphics.Color.TRANSPARENT
                    enableEdgeToEdge(SystemBarStyle.dark(clear), if (dark) SystemBarStyle.dark(clear) else SystemBarStyle.light(clear, clear))
                }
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
        shared(intent)
    }

    /** Something shared from another app. It waits in the chat until you send it. */
    private fun shared(intent: Intent?) {
        if (intent == null || intent.action != Intent.ACTION_SEND && intent.action != Intent.ACTION_SEND_MULTIPLE) return
        if (Hub.account.value == null) return Hub.note("Pair with your laptop first, then share it again.")
        intent.getStringExtra(Intent.EXTRA_TEXT)?.let { Hub.toBox.value = it.take(8000) }
        val files = if (intent.action == Intent.ACTION_SEND) listOfNotNull(IntentCompat.getParcelableExtra(intent, Intent.EXTRA_STREAM, Uri::class.java))
        else IntentCompat.getParcelableArrayListExtra(intent, Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
        // Never a file of this app itself: another app could name one that it can't read.
        val theirs = files.filter { it.scheme == "content" && it.authority?.startsWith(packageName) == false }.take(Pictures.MOST)
        if (theirs.isNotEmpty()) Pictures.add(this, theirs)
    }

    override fun onStart() {
        super.onStart()
        Voice.visible = true
        if (Hub.account.value != null) startForegroundService(Intent(this, LinkService::class.java))
    }

    override fun onStop() {
        Voice.visible = false
        if (!isChangingConfigurations) { Voice.forget(); Voice.hush() } // never listens or speaks when you can't see it
        super.onStop()
    }

    private fun listen() {
        val way = Voice.earNow(Hub.voice.value, Voice.ear.value)
        when {
            way == null -> voicePanel.value = true
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED ->
                askMicrophone.launch(Manifest.permission.RECORD_AUDIO)
            else -> Voice.listen(way)
        }
    }

    private fun takePhoto() = try { camera.launch(photo()) } catch (e: ActivityNotFoundException) { Hub.note("This phone has no camera app.") }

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

    private val mine by lazy { packageManager.getPackageInfo(packageName, 0).versionName ?: "" }

    /** Opens a page in the browser. False if there is none. */
    private fun visit(address: String): Boolean = try {
        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(address)))
        true
    } catch (e: ActivityNotFoundException) {
        Hub.note("This phone has no app for web pages.")
        false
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
        val hearing by Voice.hearing.collectAsState()
        val speaking by Voice.speaking.collectAsState()
        val loud by Voice.loud.collectAsState()
        val reading by Voice.reading.collectAsState()
        val there by Hub.version.collectAsState()
        val old = newer(there, mine)
        val step = messages.lastOrNull { it.role == "step" && it.state == "running" }
        val (doing, says) = when {
            !chatting -> Doing.OFFLINE to "Not paired yet"
            !online -> Doing.OFFLINE to status
            approvals.isNotEmpty() -> Doing.WAITING to "Waiting for your answer"
            hearing == Hearing.LISTENING -> Doing.LISTENING to "Listening"
            hearing == Hearing.UNDERSTANDING -> Doing.THINKING to "Writing down what you said"
            step != null -> Doing.WORKING to "Working: ${step.text}"
            draft.isNotEmpty() -> Doing.THINKING to "Answering"
            busy -> Doing.THINKING to "Thinking"
            speaking -> Doing.SPEAKING to "Speaking"
            else -> Doing.READY to "Ready"
        }
        var menu by remember { mutableStateOf(false) }
        var reminders by remember { mutableStateOf(false) }
        var unpairing by remember { mutableStateOf(false) }
        var themes by remember { mutableStateOf(false) }
        var about by remember { mutableStateOf(false) }
        val t = LocalTheme.current
        val plain = ButtonDefaults.textButtonColors(contentColor = t.sideText)
        Row(Modifier.fillMaxWidth().background(t.side)
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal + WindowInsetsSides.Top))
            .padding(start = 16.dp, end = 4.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Ring(doing, Modifier.size(56.dp), loud)
            Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
                Text("Laxmana", color = t.sideText, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                Text(says, color = when (doing) { Doing.WAITING -> t.amber; Doing.OFFLINE -> t.sideQuiet; else -> t.light },
                    style = MaterialTheme.typography.bodyMedium)
            }
            if (chatting) {
                if (doing != Doing.READY && doing != Doing.OFFLINE) TextButton(onClick = { Voice.hush(); send("POST", "/api/sessions/${Hub.SESSION}/stop") }, colors = plain) { Text("Stop") }
                Box {
                    TextButton(onClick = { menu = true }, colors = plain) { Text("Menu") }
                    if (old) Box(Modifier.align(Alignment.TopEnd).padding(8.dp).size(8.dp).background(t.amber, CircleShape))
                    DropdownMenu(menu, { menu = false }) {
                        if (old) DropdownMenuItem({ Text("Update to $there", fontWeight = FontWeight.Bold) }, { menu = false; about = true })
                        DropdownMenuItem({ Text("Read answers aloud: " + if (reading) "on" else "off") }, { menu = false; Voice.read(!reading) })
                        DropdownMenuItem({ Text("Voice") }, { menu = false; voicePanel.value = true })
                        DropdownMenuItem({ Text("Reminders") }, { menu = false; reminders = true })
                        DropdownMenuItem({ Text("Themes") }, { menu = false; themes = true })
                        DropdownMenuItem({ Text("About") }, { menu = false; about = true })
                        DropdownMenuItem({ Text("Unpair this phone") }, { menu = false; unpairing = true })
                    }
                }
            }
        }
        if (reminders) Reminders { reminders = false }
        if (voicePanel.value) VoicePanel { voicePanel.value = false }
        if (themes) ThemePanel { themes = false }
        if (about) About { about = false }
        if (unpairing) AlertDialog(
            onDismissRequest = { unpairing = false },
            title = { Text("Unpair this phone?") },
            text = { Text("To use it again you will need to scan a new code on the laptop.") },
            dismissButton = { TextButton(onClick = { unpairing = false }) { Text("Keep it") } },
            confirmButton = { TextButton(onClick = { unpairing = false; unpair() }) { Text("Unpair") } })
    }

    /** Every tile is drawn in the colours of its theme. */
    @Composable
    private fun ThemePanel(close: () -> Unit) {
        val chosen by Themes.chosen.collectAsState()
        val system = Themes.now("", isSystemInDarkTheme())
        AlertDialog(onDismissRequest = close, title = { Text("Themes") },
            confirmButton = { TextButton(onClick = close) { Text("Close") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), Arrangement.spacedBy(10.dp)) {
                    for (two in (listOf<Theme?>(null) + THEMES).chunked(2)) Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        for (t in two) ThemeTile(t ?: system, t?.title ?: "Like the system", chosen == (t?.name ?: ""), Modifier.weight(1f)) {
                            Themes.choose(t?.name ?: "")
                        }
                        if (two.size == 1) Spacer(Modifier.weight(1f))
                    }
                }
            })
    }

    @Composable
    private fun ThemeTile(t: Theme, title: String, on: Boolean, modifier: Modifier, choose: () -> Unit) =
        Surface(selected = on, onClick = choose, modifier = modifier, shape = RoundedCornerShape(12.dp), color = t.bg, contentColor = t.fg,
            border = BorderStroke(if (on) 3.dp else 1.dp, if (on) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outline)) {
            Column {
                Row(Modifier.fillMaxWidth().background(t.side).padding(10.dp, 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Knot(Modifier.size(30.dp), t.onSide)
                    Spacer(Modifier.weight(1f))
                    Box(Modifier.size(26.dp, 12.dp).background(t.accent, CircleShape))
                }
                Text(title, Modifier.padding(10.dp, 8.dp), style = MaterialTheme.typography.labelLarge)
            }
        }

    @Composable
    private fun About(close: () -> Unit) {
        val there by Hub.version.collectAsState()
        AlertDialog(onDismissRequest = close, title = { Text("Laxmana $mine") },
            confirmButton = { TextButton(onClick = close) { Text("Close") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), Arrangement.spacedBy(10.dp)) {
                    Box(Modifier.background(Color.Black, RoundedCornerShape(20.dp)).padding(14.dp)) { Knot(Modifier.size(76.dp), THEMES[0].onSide) }
                    if (newer(there, mine)) {
                        Text("Your laptop has version $there. On the next page, take the file that ends in Android.apk and open it. This phone stays paired.")
                        Button(onClick = { if (!visit("https://github.com/venkattejaa/laxmana/releases/latest")) close() }) { Text("Get the new version") }
                    }
                    Text("Named after Lakshmana, who drew a line that nobody may cross. Here the line is yours: Laxmana does not change your files or use your apps until you say yes.")
                    Text("Free and open source, under the MIT licence.", color = MaterialTheme.colorScheme.onSurfaceVariant)
                    for ((name, address) in listOf("Instagram: @laxmanaai" to "https://www.instagram.com/laxmanaai/",
                        "GitHub" to "https://github.com/venkattejaa/laxmana", "Report a problem" to "https://github.com/venkattejaa/laxmana/issues"))
                        OutlinedButton(onClick = { if (!visit(address)) close() }) { Text(name) }
                }
            })
    }

    @Composable
    private fun Choice(text: String, more: String, on: Boolean, choose: () -> Unit) =
        Row(Modifier.fillMaxWidth().clickable(onClick = choose).padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            RadioButton(on, null)
            Column(Modifier.padding(start = 12.dp)) {
                Text(text)
                Text(more, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }

    @Composable
    private fun VoicePanel(close: () -> Unit) {
        val laptop by Hub.voice.collectAsState()
        val ear by Voice.ear.collectAsState()
        val mouth by Voice.mouth.collectAsState()
        // It may have been changed on the laptop meanwhile.
        LaunchedEffect(Unit) { withContext(Dispatchers.IO) { runCatching { Hub.api()?.let { Hub.ask(it) } } } }
        val ears = Voice.ears(laptop)
        AlertDialog(onDismissRequest = close, title = { Text("Voice") },
            confirmButton = { TextButton(onClick = close) { Text("Close") } },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text("Who writes down what you say", fontWeight = FontWeight.Bold)
                    if (ears.isEmpty()) Text("Nobody yet. On the laptop, press Voice and choose who listens. This phone can use that too.")
                    for (e in ears) Choice(when (e) { Ear.LAPTOP -> "The laptop"; Ear.PHONE -> "This phone, offline"; Ear.SERVICE -> "This phone's speech service" },
                        when (e) {
                            Ear.LAPTOP -> "Chosen there: ${laptop.listen}"
                            Ear.PHONE -> "What you say stays on this phone"
                            Ear.SERVICE -> "May send what you say to its maker, such as Google"
                        }, e == Voice.earNow(laptop, ear)) { Voice.choose(e) }
                    Text("Who reads answers aloud", Modifier.padding(top = 16.dp), fontWeight = FontWeight.Bold)
                    for (m in Voice.mouths(laptop)) Choice(if (m == Mouth.LAPTOP) "The laptop" else "This phone, offline",
                        if (m == Mouth.LAPTOP) "Chosen there: ${laptop.speak}" else "A voice from Android's text-to-speech settings",
                        m == Voice.mouthNow(laptop, mouth)) { Voice.choose(m) }
                }
            })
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
        Column(Modifier.verticalScroll(rememberScrollState()), Arrangement.spacedBy(12.dp)) {
            Knot(Modifier.padding(top = 12.dp).size(96.dp))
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
                            val account = Account(p.url, p.fingerprint, JSONObject(reply).getString("token"), p.name)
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
        val toBox by Hub.toBox.collectAsState()
        LaunchedEffect(toBox) {
            if (toBox.isNotEmpty()) { text = (text.trimEnd() + " " + toBox).trimStart(); Hub.toBox.value = "" }
        }
        var enlarged by remember { mutableStateOf<Media?>(null) }
        enlarged?.let { Enlarged(it) { enlarged = null } }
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
                    items(messages) { Bubble(it) { m -> enlarged = m } }
                    if (draft.isNotEmpty()) item {
                        // A code block is shown as code before it is closed.
                        Bubble(Message("assistant", if (draft.split("```").size % 2 == 0) "$draft\n```" else draft))
                    }
                }
                approvals.firstOrNull()?.let { key(it.id) { ApprovalCard(it, approvals.size) } } // every card starts at its top
            }
            Composer(text) { text = it }
        }
    }

    @Composable
    private fun Composer(text: String, change: (String) -> Unit) {
        val tray by Pictures.tray.collectAsState()
        val adding by Pictures.adding.collectAsState()
        val hearing by Voice.hearing.collectAsState()
        var menu by remember { mutableStateOf(false) }
        val now by rememberUpdatedState(text)
        if (tray.isNotEmpty() || adding > 0) Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            for (a in tray) Box {
                Image(a.small.asImageBitmap(), a.name, Modifier.size(64.dp).clip(MaterialTheme.shapes.medium), contentScale = ContentScale.Crop)
                if (a.ids.size > 1) Text("${a.ids.size} pictures", Modifier.align(Alignment.BottomCenter).background(LocalTheme.current.side.copy(alpha = .8f)).padding(horizontal = 4.dp),
                    color = LocalTheme.current.sideText, style = MaterialTheme.typography.labelSmall)
                Surface(onClick = { Pictures.tray.value -= a }, modifier = Modifier.align(Alignment.TopEnd).size(28.dp),
                    shape = MaterialTheme.shapes.medium, color = LocalTheme.current.side, contentColor = LocalTheme.current.sideText) {
                    Icon(painterResource(R.drawable.ic_add), "Remove ${a.name}", Modifier.padding(4.dp).rotate(45f))
                }
            }
            if (adding > 0) Text("Adding…", color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            if (hearing == Hearing.OFF) Box {
                IconButton(onClick = { menu = true }) { Icon(painterResource(R.drawable.ic_add), "Add a picture") }
                DropdownMenu(menu, { menu = false }) {
                    DropdownMenuItem({ Text("Pictures and videos") }, {
                        menu = false
                        pick.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageAndVideo))
                    })
                    DropdownMenuItem({ Text("Take a photo") }, { menu = false; takePhoto() })
                }
            } else IconButton(onClick = { Voice.forget() }) { Icon(painterResource(R.drawable.ic_add), "Throw the recording away", Modifier.rotate(45f)) }
            OutlinedTextField(text, change, Modifier.weight(1f), placeholder = { Text(if (hearing == Hearing.LISTENING) "Speak now" else "Message Laxmana") },
                maxLines = 5, shape = MaterialTheme.shapes.extraLarge)
            when (hearing) {
                Hearing.OFF -> IconButton(onClick = { listen() }) { Icon(painterResource(R.drawable.ic_mic), "Speak") }
                Hearing.LISTENING -> FilledIconButton(onClick = { Voice.enough() }) { Icon(painterResource(R.drawable.ic_done), "Done speaking") }
                Hearing.UNDERSTANDING -> Box(Modifier.size(48.dp), Alignment.Center) { CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp) }
            }
            FilledIconButton(enabled = (text.isNotBlank() || tray.isNotEmpty()) && adding == 0 && hearing == Hearing.OFF, onClick = {
                val sent = text
                val pictures = tray
                val body = JSONObject().put("session_id", Hub.SESSION).put("text", sent.trim()).put("media", JSONArray(pictures.flatMap { it.ids }))
                Voice.hush()
                send("POST", "/api/chat", body) {
                    if (now == sent) change("") // not what was typed since
                    Pictures.tray.value -= pictures.toSet()
                }
            }) { Icon(painterResource(R.drawable.ic_send), "Send") }
        }
    }

    /** A picture of the chat, from the laptop. */
    @Composable
    private fun picture(id: String, side: Int): Bitmap? = key(id) {
        val found by produceState(if (side <= 480) Pictures.ready(id) else null) {
            if (value == null) value = withContext(Dispatchers.IO) { runCatching { Pictures.load(id, side) }.getOrNull() }
        }
        found
    }

    @Composable
    private fun Enlarged(m: Media, close: () -> Unit) = Dialog(close, DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(Color.Black.copy(alpha = .9f)).clickable(onClick = close).padding(16.dp),
            Arrangement.Center, Alignment.CenterHorizontally) {
            val big = picture(m.id, 1536)
            if (big != null) Image(big.asImageBitmap(), m.label, Modifier.weight(1f, fill = false))
            Text(if (big != null) m.label else "Loading ${m.label}…", Modifier.padding(top = 12.dp), color = Color.White)
        }
    }

    @Composable
    private fun Hello() = Column(Modifier.padding(vertical = 20.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Knot(Modifier.padding(bottom = 8.dp).size(96.dp))
        Text("What should I do?", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
        Text("I work on your laptop. I can read your documents on my own, and I ask you here before I change files, use apps or visit web pages.",
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        for (idea in listOf("How is the laptop doing?", "Find my newest notes", "Remind me tomorrow at 9:00 to "))
            OutlinedButton(onClick = { Hub.toBox.value = idea }, shape = RoundedCornerShape(12.dp)) { Text(if (idea.endsWith(" ")) idea.trimEnd() + "…" else idea) }
    }

    @Composable
    private fun Bubble(m: Message, enlarge: (Media) -> Unit = {}) {
        val quiet = MaterialTheme.colorScheme.onSurfaceVariant
        when (m.role) {
            "note" -> Text(m.text, style = MaterialTheme.typography.bodySmall, color = quiet)
            "step" -> Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                val bad = m.state == "failed"
                val color = if (bad) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
                val dot = Modifier.padding(start = 4.dp).size(10.dp)
                Box(if (m.state == "done") dot.background(color, CircleShape) else dot.border(2.dp, color, CircleShape))
                Text(m.text + if (bad || m.state == "stopped") " (${m.state})" else "", style = MaterialTheme.typography.bodySmall, color = if (bad) color else quiet)
            }
            "user" -> Column(Modifier.fillMaxWidth().padding(start = 48.dp), Arrangement.spacedBy(6.dp), Alignment.End) {
                // Always the same size, so that the chat does not jump when a picture arrives.
                if (m.media.isNotEmpty()) Row(Modifier.horizontalScroll(rememberScrollState()), Arrangement.spacedBy(6.dp)) {
                    for (p in m.media) {
                        val shape = Modifier.size(if (m.media.size == 1) 180.dp else 110.dp).clip(MaterialTheme.shapes.large)
                        val small = picture(p.id, 480)
                        if (small == null) Box(shape.background(MaterialTheme.colorScheme.surfaceVariant), Alignment.Center) { Text(p.label, color = quiet) }
                        else Image(small.asImageBitmap(), p.label, shape.clickable { enlarge(p) }, contentScale = ContentScale.Crop)
                    }
                }
                if (m.text.isNotEmpty()) Surface(color = MaterialTheme.colorScheme.surfaceVariant, contentColor = MaterialTheme.colorScheme.onSurface,
                    shape = RoundedCornerShape(18.dp, 18.dp, 5.dp, 18.dp)) { SelectionContainer { Text(m.text, Modifier.padding(16.dp, 10.dp)) } }
            }
            else -> SelectionContainer {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    for (p in remember(m.text) { pieces(m.text) }) {
                        if (!p.fixed) Text(p.text)
                        else Surface(Modifier.fillMaxWidth(), RoundedCornerShape(10.dp), MaterialTheme.colorScheme.surfaceVariant, MaterialTheme.colorScheme.onSurface) {
                            Text(p.text, Modifier.horizontalScroll(rememberScrollState()).padding(12.dp, 10.dp), softWrap = false,
                                fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                }
            }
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
        var ready by remember { mutableStateOf(false) } // a tap that was meant for something else must not land on Allow
        LaunchedEffect(a.id) { delay(600); ready = true }
        val scroll = rememberScrollState()
        // The line gets shorter as the time runs out. It stays whole if the two clocks clearly disagree.
        val share = if (left in 0..600) (left / 120f).coerceAtMost(1f) else 1f
        Card(Modifier.fuse(share, colors.tertiary), RoundedCornerShape(16.dp),
            CardDefaults.cardColors(lerp(colors.surface, colors.tertiary, .07f), colors.onSurface)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Let Laxmana ${words(a.tool)}?" + if (waiting > 1) " (1 of $waiting)" else "",
                    style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, color = colors.tertiary)
                // The buttons get their room first, so a long command can't push them off a small screen.
                Column(Modifier.weight(1f, fill = false).heightIn(max = 260.dp).verticalScroll(scroll)) {
                    a.args.forEach { (name, value) ->
                        Text(name, style = MaterialTheme.typography.labelMedium)
                        val shown = if (name == "changes") changes(value, colors.primary, colors.tertiary) else buildAnnotatedString { append(value) }
                        Surface(Modifier.fillMaxWidth().padding(top = 4.dp, bottom = 8.dp), color = colors.surface, border = BorderStroke(1.dp, colors.outline),
                            contentColor = colors.onSurface, shape = MaterialTheme.shapes.small) {
                            Text(shown, Modifier.padding(10.dp), fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                }
                if (scroll.canScrollForward) Text("More below \u25BC", style = MaterialTheme.typography.labelLarge, color = colors.tertiary)
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(onClick = { answer(a, false) }) { Text("Deny") }
                    Button(onClick = { confirmAndAllow(a) }, enabled = ready) { Text("Allow once") }
                    // Hidden if the two clocks clearly disagree.
                    if (left in 0..600) Text("%d:%02d left".format(left / 60, left % 60), style = MaterialTheme.typography.bodySmall,
                        color = colors.onSurfaceVariant)
                }
            }
        }
    }
}
