package app.laxmana

/** The same plain words as the laptop page. Your own tools keep their own names. */
private val WORDS = mapOf(
    "run_command" to "run a command",
    "run_admin" to "run a command as administrator",
    "run_python" to "run a Python script",
    "write_file" to "write a file",
    "edit_file" to "change a file",
    "restore_file" to "restore a file",
    "delete_file" to "delete a file",
    "open_app" to "open an app",
    "close_app" to "close an app",
    "open_url" to "open a link",
    "lock_screen" to "lock the screen",
    "set_volume" to "change the volume",
    "media_control" to "control what is playing",
    "play_media" to "play from YouTube",
    "get_clipboard" to "read the clipboard",
    "set_clipboard" to "replace the clipboard",
    "notify" to "show a notification",
    "set_timer" to "set a timer",
    "set_reminder" to "set a reminder",
    "screenshot" to "take a screenshot",
    "type_text" to "type text",
    "press_key" to "press a key",
    "list_windows" to "list open windows",
    "read_window" to "read a window",
    "do_steps" to "use an app",
    "read_web_page" to "read a web page",
    "search_text" to "search inside files",
    "read_file" to "read a file",
    "list_dir" to "look in a folder",
    "search_files" to "find files",
    "system_info" to "check this computer",
    "remember" to "save to memory",
    "recall" to "check its memory",
)

fun words(tool: String) = WORDS[tool] ?: "use $tool"

/** 0.10.2 is newer than 0.9.9. False if one of the two is not a version. */
fun newer(theirs: String, mine: String): Boolean {
    val (a, b) = listOf(theirs, mine).map { v -> v.split(".").map { it.toIntOrNull() ?: return false } }
    for (i in 0 until maxOf(a.size, b.size)) {
        val more = a.getOrElse(i) { 0 }.compareTo(b.getOrElse(i) { 0 })
        if (more != 0) return more > 0
    }
    return false
}
