package app.laxmana

import android.content.Context
import android.content.SharedPreferences
import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import kotlinx.coroutines.flow.MutableStateFlow
import kotlin.math.PI
import kotlin.math.sin

/** The same themes as the laptop page: tests/test_themes.py compares every colour with laxmana/web/app.css. */
class Theme(val name: String, val title: String, val dark: Boolean, colours: String) {
    private val all = colours.split(' ').map { Color(0xFF000000 or it.toLong(16)) }
    val bg = all[0]
    val fg = all[1]
    val soft = all[2]
    val line = all[3]
    val quiet = all[4]
    val accent = all[5]
    val onAccent = all[6]
    val warn = all[7]
    val bad = all[8]
    val side = all[9] // the header is dark in every theme, because the logo needs that
    val sideText = all[10]
    val sideLine = all[11]
    val light = all[12]
    val amber = all[13]
    val sideQuiet = lerp(side, sideText, .72f)
    /** Front and back of the ribbon, on the header and on the page, and the colours that only some loops have. */
    val onSide = listOf(all[14], all[15], all.getOrElse(18) { all[14] }, all.getOrElse(19) { all[15] })
    val onPage = listOf(all[16], all[17], all.getOrElse(18) { all[16] }, all.getOrElse(19) { all[17] })
}

// The order: bg fg soft line quiet accent on-accent warn bad side side-fg side-line light amber one two mark-one mark-two, then three four
val THEMES = listOf(
    Theme("night", "Night watch", true, "060809 eef3f2 1a2022 323d40 a9bab7 45d3ba 04211c ffb04a ff8f8a 000000 eef3f2 263033 45d3ba ffb04a 16b8a0 dfe963 16b8a0 dfe963"),
    Theme("day", "Daybreak", false, "e9f5ef 04343a d3e7de a9cabf 37595d 07605c ffffff 8f4300 a3262a 04252a eef7f3 1d474c 4fd6bf ffb454 16b8a0 e6ec5a 0c8f86 a3ad1c"),
    Theme("forest", "Forest", true, "0b120c ecefe2 1a241b 354636 a9b8a4 93cf7d 0c2106 f5a75c ff8d86 071009 ecefe2 223324 93cf7d ffb454 6cb562 e9dca0 6cb562 e9dca0"),
    Theme("rekha", "Rekha", true, "160d0f f8ebe4 261719 4a2c2f c6a69e ff7043 2a0c02 ffdc5e ff7f9b 0c0607 fbe9dc 3c2023 ff9d72 ffdc5e ff7043 ffe4cb ff7043 ffe4cb"),
    Theme("ocean", "Ocean", true, "07131f e3eff8 102335 24435e 96b3c9 4cc3ff 00202f ffb454 ff8d95 030a13 e3eff8 15304a 74d2ff ffb454 4cc3ff e3f4ff 4cc3ff e3f4ff"),
    Theme("holi", "Holi", true, "130b22 f5eeff 21153a 402e66 baa9d9 ff74c5 300019 ffd23f ff8b7a 0a0517 f5eeff 2c1d4d 8cf0d0 ffd23f ff74c5 8cf0d0 ff74c5 8cf0d0 ffd23f 7cc4ff"),
    Theme("leaf", "Palm leaf", false, "f2edd8 2a2412 e6dfc3 c9bf9b 62583a 4f6117 fbf9ec 8f3400 9b1f2b 211e0f f2edd8 453f24 c9d67a ffb454 a5b354 f2edd8 7d8c33 b9a96f"),
    Theme("contrast", "High contrast", true, "000000 ffffff 1c1c1c b0b0b0 e4e4e4 6fe3ff 000000 ffd800 ff9c9c 000000 ffffff 8a8a8a 6fe3ff ffd800 6fe3ff ffffff 6fe3ff ffffff"),
)
val LocalTheme = staticCompositionLocalOf { THEMES[0] }

object Themes {
    private lateinit var prefs: SharedPreferences
    /** The name of a theme. Empty: like the system. */
    val chosen = MutableStateFlow("")

    fun start(context: Context) {
        prefs = context.applicationContext.getSharedPreferences("look", Context.MODE_PRIVATE)
        chosen.value = prefs.getString("theme", null).orEmpty()
    }
    fun choose(name: String) { chosen.value = name; prefs.edit().putString("theme", name).apply() }
    fun now(name: String, dark: Boolean) = THEMES.find { it.name == name } ?: THEMES.first { it.name == if (dark) "night" else "day" }
}

@Composable
fun Look(content: @Composable () -> Unit) {
    val chosen by Themes.chosen.collectAsState()
    val t = Themes.now(chosen, isSystemInDarkTheme())
    val colors = remember(t) {
        (if (t.dark) darkColorScheme() else lightColorScheme()).copy(
            primary = t.accent, onPrimary = t.onAccent, background = t.bg, onBackground = t.fg, surface = t.bg, onSurface = t.fg,
            surfaceVariant = t.soft, onSurfaceVariant = t.quiet, outline = t.line, outlineVariant = t.line, tertiary = t.warn, onTertiary = t.bg,
            error = t.bad, onError = t.bg, surfaceTint = t.accent, surfaceContainerLowest = t.bg, surfaceContainerLow = t.soft,
            surfaceContainer = t.soft, surfaceContainerHigh = t.soft, surfaceContainerHighest = t.soft)
    }
    CompositionLocalProvider(LocalTheme provides t) { MaterialTheme(colors, content = content) }
}

enum class Doing { OFFLINE, READY, LISTENING, THINKING, WORKING, SPEAKING, WAITING }

private class Petal(val loop: Int, val front: Boolean, val path: Path)
private val petals by lazy { KNOT.map { (loop, front, d) -> Petal(loop, front, PathParser().parsePathString(d).toPath()) } }

/** Draws the logo around the middle. wide: how wide it is. grow and turned: the size and angle of each of its four loops. */
private fun DrawScope.knot(colours: List<Color>, wide: Float, alpha: Float = 1f, turned: (Int) -> Float = { 0f }, grow: (Int) -> Float = { 1f }) {
    val middle = center
    for (p in petals) {
        val s = wide / 512f * grow(p.loop)
        val colour = when { p.loop == 1 && p.front -> colours[2]; p.loop == 3 && !p.front -> colours[3]; p.front -> colours[0]; else -> colours[1] }
        withTransform({
            translate(middle.x, middle.y)
            rotate(turned(p.loop), Offset.Zero)
            scale(s, s, Offset.Zero)
            translate(-455f, -456f)
        }) { drawPath(p.path, colour, alpha) }
    }
}

/** From 0 to 1 once, when it first comes on the screen. Each loop starts a little after the one before. */
@Composable
private fun weaving(): State<Float> {
    val woven = remember { Animatable(0f) }
    LaunchedEffect(Unit) { woven.animateTo(1f, tween(900, easing = LinearEasing)) }
    return woven.asState()
}
private fun part(woven: Float, loop: Int) = FastOutSlowInEasing.transform(((woven - loop * .13f) / .6f).coerceIn(0f, 1f))

/** The logo alone. */
@Composable
fun Knot(modifier: Modifier = Modifier, colours: List<Color> = LocalTheme.current.onPage) {
    val woven by weaving()
    Canvas(modifier) { knot(colours, size.width, turned = { -70f * (1 - part(woven, it)) }, grow = { part(woven, it) }) }
}

/** The logo shows what Laxmana is doing. The ring around it is the line that nobody may cross: it closes and turns amber when Laxmana
 *  needs permission. It moves only while something is happening, to save the battery, and not at all if animations are turned off in Android. */
@Composable
fun Ring(doing: Doing, modifier: Modifier = Modifier, loud: Float = 0f) {
    val t = LocalTheme.current
    val color = when (doing) { Doing.OFFLINE -> t.sideQuiet; Doing.WAITING -> t.amber; else -> t.light }
    val colours = if (doing == Doing.WAITING) lerp(t.amber, Color.White, .55f).let { listOf(t.amber, it, t.amber, it) } else t.onSide
    val woven by weaving()
    key(doing) {
        val still = remember { mutableFloatStateOf(0f) }
        val moving = doing != Doing.READY && doing != Doing.OFFLINE && doing != Doing.LISTENING
        val turn by if (!moving) still else rememberInfiniteTransition(label = "ring").animateFloat(
            0f, 1f, infiniteRepeatable(tween(if (doing == Doing.WORKING) 5000 else 1600, easing = LinearEasing)), label = "turn")
        Canvas(modifier) {
            val line = size.minDimension * .04f
            val r = size.minDimension / 2 - line
            fun arc(start: Float, sweep: Float) = drawArc(color, start, sweep, false, Offset(center.x - r, center.y - r),
                Size(r * 2, r * 2), style = Stroke(line, cap = StrokeCap.Round))
            // Each loop swells after the one before it.
            fun beat(loop: Int, times: Int): Float {
                val at = (turn * times + 1 - loop * .25f) % 1
                return if (at < .5f) 1 + .16f * sin(at * 2 * PI.toFloat()) else 1f
            }
            drawCircle(t.sideLine, r, style = Stroke(line * .6f))
            when (doing) {
                Doing.READY -> arc(-60f, 280f)
                Doing.LISTENING -> { // it grows with your voice
                    drawCircle(color.copy(alpha = .3f), r * (.3f + .7f * loud))
                    arc(0f, 360f)
                }
                Doing.SPEAKING -> repeat(3) { drawCircle(color.copy(alpha = 1 - (turn + it / 3f) % 1), r * ((turn + it / 3f) % 1), style = Stroke(line * .6f)) }
                Doing.THINKING -> arc(turn * 360, 110f)
                Doing.WORKING -> repeat(4) { arc(turn * 360 + it * 90, 50f) }
                Doing.WAITING -> {
                    drawCircle(color.copy(alpha = .35f * (1 - turn)), r * (.6f + .5f * turn))
                    arc(0f, 360f)
                }
                Doing.OFFLINE -> repeat(4) { arc(it * 90f, 14f) }
            }
            knot(colours, r * 1.36f, if (doing == Doing.OFFLINE) .4f else 1f, { -70f * (1 - part(woven, it)) }) { loop ->
                part(woven, loop) * when (doing) {
                    Doing.WORKING -> beat(loop, 3)
                    Doing.SPEAKING -> beat(loop % 2 * 2, 2)
                    Doing.THINKING -> 1 + .04f * sin(turn * 2 * PI.toFloat())
                    Doing.LISTENING -> .9f + .3f * loud
                    Doing.WAITING -> .92f
                    else -> 1f
                }
            }
        }
    }
}

/** A line around a request, which gets shorter as its time runs out. */
fun Modifier.fuse(share: Float, color: Color) = drawWithContent {
    drawContent()
    val wide = 2.5.dp.toPx()
    val around = Path().apply { addRoundRect(RoundRect(Rect(Offset.Zero, size).deflate(wide / 2), CornerRadius(15.dp.toPx()))) }
    drawPath(around, color.copy(alpha = .3f), style = Stroke(wide))
    val whole = PathMeasure().apply { setPath(around, false) }
    val left = Path()
    if (whole.getSegment(0f, whole.length * share, left, true)) drawPath(left, color, style = Stroke(wide, cap = StrokeCap.Round))
}

/** A part of an answer. fixed: code or a table, whose columns must stay in place. */
class Piece(val text: AnnotatedString, val fixed: Boolean)

private val CODE = Regex("```[^\\n`]*\\n([\\s\\S]*?)```\\n?")
private val INLINE = Regex("`([^`\\n]+)`|\\*\\*([^*\\n]+)\\*\\*")
private val HEADING = Regex("#{1,6} +(\\S.*)")
private val BULLET = Regex("(\\s{0,12})[-*] +(\\S.*)")
/** The line under the first row of a table. */
private fun under(line: String) = '-' in line && line.all { it in "|:-" || it.isWhitespace() }

private fun AnnotatedString.Builder.inline(text: String) {
    var at = 0
    for (m in INLINE.findAll(text)) {
        append(text.substring(at, m.range.first))
        val code = m.groups[1]
        if (code != null) withStyle(SpanStyle(fontFamily = FontFamily.Monospace)) { append(code.value) }
        else withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(m.groups[2]!!.value) }
        at = m.range.last + 1
    }
    append(text.substring(at))
}

private fun table(lines: List<String>): AnnotatedString {
    val rows = lines.filterIndexed { i, _ -> i != 1 }.map { l ->
        l.trim().removePrefix("|").removeSuffix("|").split("|").map { it.trim().replace("**", "").replace("`", "") } }
    val wide = List(rows.maxOf { it.size }) { c -> rows.maxOf { it.getOrElse(c) { "" }.length }.coerceAtMost(60) }
    return buildAnnotatedString {
        rows.forEachIndexed { i, row ->
            if (i > 0) append("\n")
            val line = wide.mapIndexed { c, w -> row.getOrElse(c) { "" }.padEnd(w) }.joinToString("   ").trimEnd()
            withStyle(SpanStyle(fontWeight = if (i == 0) FontWeight.Bold else null)) { append(line) }
        }
    }
}

/** The Markdown that models write: code, tables, headings, lists, `code` and **bold**. A link stays text with its whole address. */
fun pieces(text: String): List<Piece> {
    val found = mutableListOf<Piece>()
    fun words(part: String) {
        val lines = part.split("\n")
        val plain = mutableListOf<String>()
        fun flush() {
            while (plain.firstOrNull()?.isBlank() == true) plain.removeAt(0)
            while (plain.lastOrNull()?.isBlank() == true) plain.removeAt(plain.lastIndex)
            if (plain.isNotEmpty()) found += Piece(buildAnnotatedString {
                plain.forEachIndexed { i, line ->
                    if (i > 0) append("\n")
                    val heading = HEADING.matchEntire(line)
                    val bullet = BULLET.matchEntire(line)
                    if (heading != null) withStyle(SpanStyle(fontWeight = FontWeight.Bold, fontSize = 1.15.em)) { inline(heading.groupValues[1]) }
                    else if (bullet != null) { append(bullet.groupValues[1] + "\u2022  "); inline(bullet.groupValues[2]) }
                    else inline(line)
                }
            }, false)
            plain.clear()
        }
        var i = 0
        while (i < lines.size) {
            if (lines[i].trimStart().startsWith("|") && i + 1 < lines.size && under(lines[i + 1])) {
                flush()
                var end = i
                while (end < lines.size && lines[end].trimStart().startsWith("|")) end++
                found += Piece(table(lines.subList(i, maxOf(end, i + 2))), true)
                i = maxOf(end, i + 2)
            } else plain += lines[i++]
        }
        flush()
    }
    var at = 0
    for (m in CODE.findAll(text)) {
        words(text.substring(at, m.range.first))
        found += Piece(AnnotatedString(m.groupValues[1].trimEnd()), true)
        at = m.range.last + 1
    }
    words(text.substring(at))
    return found
}
