package app.laxmana

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONArray
import org.json.JSONObject

/** state is only for steps: running, done, failed or stopped. */
data class Message(val role: String, val text: String, val state: String = "")

data class Approval(val id: String, val tool: String, val digest: String, val expires: Double,
                    val args: List<Pair<String, String>>) {
    companion object {
        fun from(o: JSONObject): Approval {
            val args = o.getJSONObject("args")
            return Approval(o.getString("id"), o.getString("tool"), o.getString("digest"), o.getDouble("expires"),
                args.keys().asSequence().map { it to args.getString(it) }.toList())
        }
    }
}

/** What the screen shows. The service writes it, the activity reads it. */
object Hub {
    const val SESSION = "main" // same chat as the laptop page
    val account = MutableStateFlow<Account?>(null)
    val link = MutableStateFlow<PairLink?>(null) // the scanned code, until you answer. Kept here so turning the phone doesn't lose it
    val status = MutableStateFlow("Not connected")
    val online = MutableStateFlow(false)
    val busy = MutableStateFlow(false)
    val messages = MutableStateFlow<List<Message>>(emptyList())
    val approvals = MutableStateFlow<List<Approval>>(emptyList())
    val draft = MutableStateFlow("") // the answer while it is being written, always the whole text so far

    fun api(): Api? = account.value?.let { Api(it.url, it.fingerprint, it.token) }

    fun note(text: String) = messages.update { it + Message("note", text) }

    /** Marks the newest step that is still running. */
    private fun endStep(state: String) = messages.update { list ->
        val i = list.indexOfLast { it.role == "step" && it.state == "running" }
        if (i < 0) list else list.toMutableList().also { it[i] = it[i].copy(state = state) }
    }

    fun reload(api: Api) {
        val working = JSONObject(api.call("GET", "/api/status")).getJSONArray("busy")
        val chat = JSONArray(api.call("GET", "/api/sessions/$SESSION/messages"))
        val waiting = JSONArray(api.call("GET", "/api/approvals"))
        messages.value = List(chat.length()) { i ->
            chat.getJSONObject(i).let { Message(it.getString("role"), it.getString("content")) }
        }
        approvals.value = List(waiting.length()) { Approval.from(waiting.getJSONObject(it)) }
        draft.value = ""
        busy.value = (0 until working.length()).any { working.getString(it) == SESSION }
    }

    fun onEvent(e: JSONObject) {
        when (e.getString("type")) {
            "approval" -> {
                val a = Approval.from(e.getJSONObject("approval"))
                approvals.update { list -> list.filter { it.id != a.id } + a }
            }
            "approval_closed" -> approvals.update { list -> list.filter { it.id != e.getString("id") } }
            "notice" -> note(e.getString("detail"))
            else -> if (e.optString("session_id") == SESSION) when (e.getString("type")) {
                "message" -> {
                    val mine = e.getString("role") == "user"
                    if (mine) busy.value = true
                    messages.update { it + Message(e.getString("role"), e.getString("content")) }
                    if (!mine) draft.value = "" // after adding it: a list that gets shorter for a moment would jump
                }
                "tool" -> if (e.getString("state") == "running") {
                    messages.update { it + Message("step", words(e.getString("tool")), "running") }
                } else endStep(e.getString("state"))
                "draft" -> draft.value = e.getString("content")
                "idle" -> { busy.value = false; draft.value = ""; endStep("stopped") }
                "error" -> note(e.getString("detail"))
                "chat_deleted" -> messages.value = emptyList()
            }
        }
    }

    fun reset() {
        account.value = null
        messages.value = emptyList()
        approvals.value = emptyList()
        online.value = false
        busy.value = false
        draft.value = ""
        status.value = "Not connected"
    }
}
