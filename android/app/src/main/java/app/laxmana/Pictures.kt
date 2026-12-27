package app.laxmana

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ImageDecoder
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.provider.OpenableColumns
import android.util.LruCache
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.URLEncoder
import java.nio.ByteBuffer
import java.util.concurrent.Executors
import kotlin.math.max
import kotlin.math.roundToInt
import kotlin.math.sqrt

/** A picture in the chat. The laptop keeps it. */
data class Media(val id: String, val label: String)

/** One picture, or the pictures of one video, that wait for the next message. They are already small, and on the laptop. */
data class Added(val name: String, val ids: List<String>, val small: Bitmap)

/** Pictures and videos to send. As on the laptop page, a video becomes a few pictures with their times and without its sound. */
object Pictures {
    const val MOST = 16
    private const val FROM_VIDEO = 12
    val tray = MutableStateFlow<List<Added>>(emptyList())
    val adding = MutableStateFlow(0) // how many are being made small and sent to the laptop
    private val line = Executors.newSingleThreadExecutor() // one after the other: photos from a camera take a lot of memory
    private val seen = LruCache<String, Bitmap>(40)

    fun photo(context: Context) = File(File(context.cacheDir, "photos").apply { mkdirs() }, "photo.jpg")

    fun add(context: Context, uris: List<Uri>) {
        val app = context.applicationContext
        val api = Hub.api() ?: return
        adding.update { it + uris.size }
        for (uri in uris) line.execute {
            try {
                add(app, api, uri)
            } catch (e: ApiError) {
                Hub.note(inWords(e))
            } catch (e: OutOfMemoryError) {
                Hub.note("This one is too big for the phone's memory.")
            } catch (e: Exception) {
                Hub.note("This picture or video could not be added: ${e.message ?: e.javaClass.simpleName}")
            } finally {
                if (uri.authority == "${app.packageName}.photos") photo(app).delete() // it was taken for this message only
                adding.update { it - 1 }
            }
        }
    }

    private fun add(app: Context, api: Api, uri: Uri) {
        val video = app.contentResolver.getType(uri).orEmpty().startsWith("video/")
        val room = MOST - tray.value.sumOf { it.ids.size }
        if (room < (if (video) 2 else 1)) return Hub.note("One message can have $MOST pictures. A video counts as up to $FROM_VIDEO.")
        val name = nameOf(app, uri)
        val pictures = (if (video) fromVideo(app, uri, name) else listOf(name to fromPicture(app, uri))).take(room)
        val ids = pictures.map { (label, picture) ->
            val jpeg = ByteArrayOutputStream().also { picture.compress(Bitmap.CompressFormat.JPEG, 85, it) }.toByteArray()
            val path = "/api/media?session_id=${Hub.SESSION}&label=" + URLEncoder.encode(label.take(120), "UTF-8")
            JSONObject(String(api.raw("POST", path, jpeg, "image/jpeg", 60_000))).getString("id")
        }
        val small = pictures[0].second.let { p -> fit(p.width, p.height, 240).let { (w, h) -> Bitmap.createScaledBitmap(p, w, h, true) } }
        tray.update { it + Added(name, ids, small) }
    }

    private fun nameOf(app: Context, uri: Uri): String = runCatching {
        app.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        }
    }.getOrNull()?.takeIf { it.isNotBlank() }?.take(80) ?: "Photo"

    /** The biggest size with the same shape that fits: at most this long, and at most 2 megapixels. */
    private fun fit(width: Int, height: Int, side: Int): Pair<Int, Int> {
        val scale = minOf(1.0, side.toDouble() / max(width, height), sqrt(2_000_000.0 / width / height))
        return max(1, (width * scale).roundToInt()) to max(1, (height * scale).roundToInt())
    }

    private fun decode(source: ImageDecoder.Source, side: Int): Bitmap = ImageDecoder.decodeBitmap(source) { decoder, info, _ ->
        decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        val (w, h) = fit(info.size.width, info.size.height, side)
        decoder.setTargetSize(w, h)
    }

    private fun fromPicture(app: Context, uri: Uri): Bitmap {
        val picture = decode(ImageDecoder.createSource(app.contentResolver, uri), 1536)
        if (!picture.hasAlpha()) return picture
        return Bitmap.createBitmap(picture.width, picture.height, Bitmap.Config.ARGB_8888).also {
            Canvas(it).apply { drawColor(Color.WHITE); drawBitmap(picture, 0f, 0f, null) } // see-through parts would turn black
        }
    }

    private fun fromVideo(app: Context, uri: Uri, name: String): List<Pair<String, Bitmap>> = MediaMetadataRetriever().use { m ->
        m.setDataSource(app, uri)
        val long = m.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()?.takeIf { it > 0 }
            ?: throw IllegalArgumentException("$name has no picture")
        val count = (long / 1000.0).roundToInt().coerceIn(2, FROM_VIDEO)
        (0 until count).mapNotNull { i ->
            val at = ((i + 0.5) * long / count).toLong()
            val time = if (long < 10_000) "%.1f seconds".format(java.util.Locale.ROOT, at / 1000.0) else "%d:%02d".format(at / 60_000, at / 1000 % 60)
            m.getScaledFrameAtTime(at * 1000, MediaMetadataRetriever.OPTION_CLOSEST, 768, 768)?.let { "Video $name at $time" to it }
        }.ifEmpty { throw IllegalArgumentException("$name has no picture") }
    }

    /** A picture of the chat for the screen. Asks the laptop, so not on the main thread. */
    fun load(id: String, side: Int): Bitmap? {
        val small = side <= 480
        if (small) seen[id]?.let { return it }
        val data = Hub.api()?.raw("GET", "/api/media/" + URLEncoder.encode(id, "UTF-8")) ?: return null
        return decode(ImageDecoder.createSource(ByteBuffer.wrap(data)), side).also { if (small) seen.put(id, it) }
    }

    fun ready(id: String): Bitmap? = seen[id]

    fun reset() {
        tray.value = emptyList()
        seen.evictAll()
    }
}
