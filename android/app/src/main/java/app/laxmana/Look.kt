package app.laxmana

import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle

// The same colours as the laptop page.
val Side = Color(0xFF0C3336)
val SideLine = Color(0xFF2A5558)
val SideText = Color(0xFFE6F1EE)
val Light = Color(0xFF7FE0D2)
val Amber = Color(0xFFFFB454)
val Grey = Color(0xFFA9BDB9)

private val Day = lightColorScheme(
    primary = Color(0xFF0B6E6E), onPrimary = Color.White, background = Color.White, onBackground = Color(0xFF14201F),
    surface = Color.White, onSurface = Color(0xFF14201F), surfaceVariant = Color(0xFFEEF3F1), onSurfaceVariant = Color(0xFF52625F),
    outline = Color(0xFFCDD8D5), tertiary = Color(0xFF9A4A00), error = Color(0xFFA3262A))
private val Night = darkColorScheme(
    primary = Color(0xFF5CC4B8), onPrimary = Color(0xFF06211F), background = Color(0xFF0F1716), onBackground = Color(0xFFE4ECE9),
    surface = Color(0xFF0F1716), onSurface = Color(0xFFE4ECE9), surfaceVariant = Color(0xFF1A2523), onSurfaceVariant = Color(0xFF9DB0AB),
    outline = Color(0xFF34433F), tertiary = Color(0xFFF0A35A), error = Color(0xFFFF8D86))

@Composable
fun Look(content: @Composable () -> Unit) = MaterialTheme(if (isSystemInDarkTheme()) Night else Day, content = content)

enum class Doing { OFFLINE, READY, LISTENING, THINKING, WORKING, SPEAKING, WAITING }

/** Shows what Laxmana is doing. It closes and turns amber when it needs permission. It moves only while something is
 *  happening, to save the battery, and not at all if animations are turned off in Android. */
@Composable
fun Ring(doing: Doing, modifier: Modifier = Modifier, loud: Float = 0f) {
    val color = when (doing) { Doing.OFFLINE -> Grey; Doing.WAITING -> Amber; else -> Light }
    key(doing) {
        val still = remember { mutableFloatStateOf(0f) }
        val moving = doing != Doing.READY && doing != Doing.OFFLINE && doing != Doing.LISTENING
        val turn by if (!moving) still else rememberInfiniteTransition(label = "ring").animateFloat(
            0f, 1f, infiniteRepeatable(tween(if (doing == Doing.WORKING) 5000 else 1600, easing = LinearEasing)), label = "turn")
        Canvas(modifier) {
            val line = size.minDimension * .045f
            val r = size.minDimension / 2 - line
            fun arc(start: Float, sweep: Float) = drawArc(color, start, sweep, false, Offset(center.x - r, center.y - r),
                Size(r * 2, r * 2), style = Stroke(line, cap = StrokeCap.Round))
            drawCircle(SideLine, r, style = Stroke(line * .6f))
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
            drawCircle(color, r * .2f)
        }
    }
}

/** Shows ```code```, `code` and **bold**. */
fun rich(text: String): AnnotatedString = buildAnnotatedString {
    val marks = Regex("```[^\\n`]*\\n([\\s\\S]*?)```|`([^`\\n]+)`|\\*\\*([^*\\n]+)\\*\\*")
    var at = 0
    for (m in marks.findAll(text)) {
        append(text.substring(at, m.range.first))
        val bold = m.groups[3]
        if (bold != null) withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { append(bold.value) }
        else withStyle(SpanStyle(fontFamily = FontFamily.Monospace)) { append((m.groups[1] ?: m.groups[2])!!.value.trimEnd()) }
        at = m.range.last + 1
    }
    append(text.substring(at))
}
