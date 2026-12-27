package app.laxmana

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Locale
import java.util.concurrent.Callable
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutionException
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import kotlin.math.abs

/** Who turns speech into text. */
enum class Ear { LAPTOP, PHONE, SERVICE }

/** Who reads aloud. */
enum class Mouth { LAPTOP, PHONE }

enum class Hearing { OFF, LISTENING, UNDERSTANDING }

/** Speech in both directions. What was said only ever becomes text in the message box: it can't answer a request.
 *
 *  Nothing changes quietly from this phone to a service on the internet. Android's own speech service may send sound to one,
 *  so it is used only after you choose it. */
object Voice {
    private const val RATE = 16_000
    private const val LONGEST = 120 // seconds, the same as on the laptop page
    private lateinit var app: Context
    private lateinit var prefs: SharedPreferences
    private val main = Handler(Looper.getMainLooper())

    val hearing = MutableStateFlow(Hearing.OFF)
    val loud = MutableStateFlow(0f) // 0 to 1, while the laptop's way of listening is used
    val speaking = MutableStateFlow(false)
    val reading = MutableStateFlow(false)
    val ear = MutableStateFlow<Ear?>(null) // null until you choose
    val mouth = MutableStateFlow<Mouth?>(null)
    @Volatile var visible = false // it only reads aloud while you have the app open

    @Volatile private var attempt = 0 // changes when a recording is thrown away
    @Volatile private var talk = 0 // changes when reading aloud has to stop
    private var recognizer: SpeechRecognizer? = null
    private var speech: TextToSpeech? = null

    fun start(context: Context) {
        if (::app.isInitialized) return
        app = context.applicationContext
        prefs = app.getSharedPreferences("voice", Context.MODE_PRIVATE)
        reading.value = prefs.getBoolean("reading", false)
        ear.value = Ear.entries.find { it.name == prefs.getString("ear", null) }
        mouth.value = Mouth.entries.find { it.name == prefs.getString("mouth", null) }
    }

    fun choose(e: Ear) { ear.value = e; prefs.edit().putString("ear", e.name).apply() }
    fun choose(m: Mouth) { mouth.value = m; prefs.edit().putString("mouth", m.name).apply(); hush() }
    fun read(on: Boolean) { reading.value = on; prefs.edit().putBoolean("reading", on).apply(); if (!on) hush() }

    /** The ways that are there now. */
    fun ears(laptop: LaptopVoice): List<Ear> = buildList {
        if (laptop.listen.isNotEmpty()) add(Ear.LAPTOP)
        if (Build.VERSION.SDK_INT >= 31 && SpeechRecognizer.isOnDeviceRecognitionAvailable(app)) add(Ear.PHONE)
        if (SpeechRecognizer.isRecognitionAvailable(app)) add(Ear.SERVICE)
    }

    fun mouths(laptop: LaptopVoice): List<Mouth> = if (laptop.speak.isNotEmpty()) listOf(Mouth.LAPTOP, Mouth.PHONE) else listOf(Mouth.PHONE)

    /** What is used now, or null if you have to choose first. */
    fun earNow(laptop: LaptopVoice, chosen: Ear?): Ear? {
        val there = ears(laptop)
        return if (chosen != null) chosen.takeIf { it in there } else there.firstOrNull { it != Ear.SERVICE }
    }

    fun mouthNow(laptop: LaptopVoice, chosen: Mouth?): Mouth = chosen?.takeIf { it in mouths(laptop) }
        ?: if (chosen == null) mouths(laptop).first() else Mouth.PHONE

    // Listening. All of this is called on the main thread.

    fun listen(way: Ear) {
        if (hearing.value != Hearing.OFF) return
        hush() // or it would hear itself
        if (way == Ear.LAPTOP) record() else recognize(way == Ear.PHONE)
    }

    /** Ends the recording and turns it into text. */
    fun enough() {
        if (hearing.value != Hearing.LISTENING) return
        hearing.value = Hearing.UNDERSTANDING
        recognizer?.stopListening()
    }

    /** Throws the recording away. */
    fun forget() {
        attempt++
        recognizer?.apply { cancel(); destroy() }
        recognizer = null
        hearing.value = Hearing.OFF
    }

    private fun heard(mine: Int, text: String) {
        if (mine != attempt) return
        forget()
        if (text.isBlank()) Hub.note("I heard no words.") else Hub.toBox.value = text.trim()
    }

    private fun failed(mine: Int, why: String) {
        if (mine != attempt) return
        forget()
        Hub.note(why)
    }

    /** Records here, and lets whoever you chose on the laptop write it down. */
    @SuppressLint("MissingPermission") // the screen asks for it first
    private fun record() {
        val api = Hub.api() ?: return
        val mine = attempt
        val size = maxOf(AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT), RATE / 5)
        val mic = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, size * 4)
        } catch (e: RuntimeException) { null }
        if (mic == null || mic.state != AudioRecord.STATE_INITIALIZED) {
            mic?.release()
            return Hub.note("The microphone can't be used now. Another app may be using it.")
        }
        hearing.value = Hearing.LISTENING
        thread(name = "laxmana-microphone") {
            val sound = ByteArrayOutputStream()
            try {
                val part = ByteArray(size)
                mic.startRecording()
                while (mine == attempt && hearing.value == Hearing.LISTENING && sound.size() < RATE * 2 * LONGEST) {
                    val got = mic.read(part, 0, part.size)
                    if (got <= 0) break
                    sound.write(part, 0, got)
                    loud.value = loudness(part, got)
                }
                mic.stop()
            } catch (e: IllegalStateException) {
                main.post { failed(mine, "The microphone stopped working.") }
                return@thread
            } finally {
                mic.release()
                loud.value = 0f
            }
            main.post { if (mine == attempt) hearing.value = Hearing.UNDERSTANDING }
            try {
                val answer = api.raw("POST", "/api/listen", wav(sound.toByteArray()), "audio/wav", 130_000)
                main.post { heard(mine, JSONObject(String(answer)).getString("text")) }
            } catch (e: Exception) {
                main.post { failed(mine, inWords(e)) }
            }
        }
    }

    private fun loudness(part: ByteArray, size: Int): Float {
        val samples = ByteBuffer.wrap(part, 0, size).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
        var most = 0
        while (samples.hasRemaining()) most = maxOf(most, abs(samples.get().toInt()))
        return (most / 12_000f).coerceAtMost(1f)
    }

    private fun wav(sound: ByteArray): ByteArray = ByteBuffer.allocate(44 + sound.size).order(ByteOrder.LITTLE_ENDIAN)
        .put("RIFF".toByteArray()).putInt(36 + sound.size).put("WAVEfmt ".toByteArray()).putInt(16).putShort(1).putShort(1)
        .putInt(RATE).putInt(RATE * 2).putShort(2).putShort(16).put("data".toByteArray()).putInt(sound.size).put(sound).array()

    /** Android listens. Offline, the sound stays on this phone. */
    private fun recognize(offline: Boolean) {
        val mine = attempt
        val r = if (offline && Build.VERSION.SDK_INT >= 31) SpeechRecognizer.createOnDeviceSpeechRecognizer(app)
        else SpeechRecognizer.createSpeechRecognizer(app)
        recognizer = r
        r.setRecognitionListener(object : RecognitionListener {
            override fun onResults(results: Bundle) =
                heard(mine, results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty())
            override fun onError(error: Int) = failed(mine, why(error))
            override fun onEndOfSpeech() { if (mine == attempt) hearing.value = Hearing.UNDERSTANDING }
            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        hearing.value = Hearing.LISTENING
        r.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM))
    }

    private fun why(error: Int) = when (error) {
        SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "I heard no words."
        SpeechRecognizer.ERROR_AUDIO -> "The microphone can't be used now. Another app may be using it."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "The speech service of this phone may not use the microphone. Android's settings can change that."
        SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "The speech service of this phone needs the internet, and can't reach it."
        12, 13 -> "This phone can't understand your language offline yet. Add it in Android's settings for speech, or choose another way under Menu, Voice."
        else -> "Android could not listen (error $error). You can choose another way under Menu, Voice."
    }

    // Reading aloud.

    fun hush() {
        talk++
        speech?.stop()
        speaking.value = false
    }

    /** Reads an answer, if you turned that on and are looking at the app. Can be called from any thread. */
    fun answer(text: String) {
        if (!::app.isInitialized || !reading.value || !visible) return
        main.post {
            if (hearing.value == Hearing.OFF) say(text)
        }
    }

    private fun say(answer: String) {
        hush()
        val text = answer.replace(Regex("```[\\s\\S]*?(```|$)"), " ").replace(Regex("\\*\\*|`"), "").trim().take(1500)
        if (text.isEmpty()) return
        val laptop = Hub.voice.value
        if (mouthNow(laptop, mouth.value) == Mouth.LAPTOP) sayWithLaptop(pieces(text, laptop.piece)) else sayHere(text)
    }

    private fun sayHere(text: String) {
        val mine = talk
        speech?.let { return speak(it, text) }
        speech = TextToSpeech(app) { status ->
            main.post { // it can answer before the line above has kept it
                val s = speech
                if (status != TextToSpeech.SUCCESS || s == null) {
                    speech = null
                    Hub.note("This phone can't read aloud: it has no text-to-speech app.")
                } else if (mine == talk) speak(s, text)
            }
        }
    }

    private fun speak(s: TextToSpeech, text: String) {
        // Some of Android's voices send the text to the internet. Those are never used.
        val here = runCatching { s.voices }.getOrNull().orEmpty()
            .filter { !it.isNetworkConnectionRequired && TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED !in it.features }
        val mine = Locale.getDefault()
        val voice = here.find { it.name == s.voice?.name } ?: here.find { it.locale == mine }
            ?: here.find { it.locale.language == mine.language } ?: here.firstOrNull()
            ?: return Hub.note("This phone has no voice that works offline. Android's settings for text-to-speech can add one.")
        s.voice = voice
        s.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String?) { speaking.value = id == talk.toString() }
            override fun onDone(id: String?) { if (id == talk.toString()) speaking.value = false }
            @Deprecated("Android still asks for it") override fun onError(id: String?) = onDone(id)
        })
        s.speak(text, TextToSpeech.QUEUE_FLUSH, null, talk.toString())
    }

    /** Whole sentences, so that the first one is heard soon. */
    private fun pieces(text: String, most: Int): List<String> {
        val out = mutableListOf("")
        for (sentence in text.split(Regex("(?<=[.!?\\n।])\\s+"))) for (part in sentence.chunked(most)) {
            if (out.last().length + part.length + 1 > most) out += part else out[out.size - 1] = (out.last() + " " + part)
        }
        return out.map { it.trim() }.filter { it.isNotEmpty() }
    }

    private fun sayWithLaptop(list: List<String>) {
        val api = Hub.api() ?: return
        val mine = talk
        fun fetch(text: String) = FutureTask(Callable {
            api.raw("POST", "/api/speak", JSONObject().put("text", text).toString().toByteArray(), readTimeout = 130_000)
        }).also { thread { it.run() } }
        thread(name = "laxmana-reading") {
            try {
                var next = fetch(list[0])
                for (i in list.indices) {
                    val sound = next.get()
                    if (mine != talk) return@thread
                    if (i + 1 < list.size) next = fetch(list[i + 1])
                    speaking.value = true
                    play(sound, mine)
                }
            } catch (e: ExecutionException) {
                if (mine == talk) Hub.note("Not read aloud: " + inWords(e.cause ?: e))
            } catch (e: Exception) {
                if (mine == talk) Hub.note("Not read aloud: this phone can't play the sound.")
            } finally {
                if (mine == talk) speaking.value = false
            }
        }
    }

    private class Sound(private val data: ByteArray) : MediaDataSource() {
        override fun getSize() = data.size.toLong()
        override fun close() {}
        override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
            if (position >= data.size) return -1
            val count = minOf(size, data.size - position.toInt())
            System.arraycopy(data, position.toInt(), buffer, offset, count)
            return count
        }
    }

    private fun play(sound: ByteArray, mine: Int) {
        val over = CountDownLatch(1)
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            player.setOnCompletionListener { over.countDown() }
            player.setOnErrorListener { _, _, _ -> over.countDown(); true }
            player.setDataSource(Sound(sound))
            player.prepare()
            player.start()
            while (mine == talk && !over.await(100, TimeUnit.MILLISECONDS)) { /* it plays */ }
        } finally {
            player.release()
        }
    }
}
