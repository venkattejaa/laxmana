package app.laxmana

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONArray
import org.json.JSONObject

data class Message(val role: String, val text: String)

data class Approval(val id: String, val tool: String, val digest: String, val args: List<Pair<String, String>>) {
    companion object {
        fun from(o: JSONObject): Approval {
            val args = o.getJSONObject("args")
            return Approval(o.getString("id"), o.getString("tool"), o.getString("digest"),
                args.keys().asSequence().map { it to args.getString(it) }.toList())
        }
    }
}

/** What the screen shows. The service writes it, the activity reads it. */
object Hub {
    const val SESSION = "main" // same chat as the laptop page
    val account = MutableStateFlow<Account?>(null)
    val status = MutableStateFlow("Not connected")
    val messages = MutableStateFlow<List<Message>>(emptyList())
    val approvals = MutableStateFlow<List<Approval>>(emptyList())

    fun api(): Api? = account.value?.let { Api(it.url, it.fingerprint, it.token) }

    fun note(text: String) = messages.update { it + Message("note", text) }

    fun reload(api: Api) {
        val chat = JSONArray(api.call("GET", "/api/sessions/$SESSION/messages"))
        val waiting = JSONArray(api.call("GET", "/api/approvals"))
        messages.value = List(chat.length()) { i ->
            chat.getJSONObject(i).let { Message(it.getString("role"), it.getString("content")) }
        }
        approvals.value = List(waiting.length()) { Approval.from(waiting.getJSONObject(it)) }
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
                "message" -> messages.update { it + Message(e.getString("role"), e.getString("content")) }
                "tool" -> note("${e.getString("tool")}: ${e.getString("state")}")
                "error" -> note(e.getString("detail"))
                "chat_deleted" -> messages.value = emptyList()
            }
        }
    }

    fun reset() {
        account.value = null
        messages.value = emptyList()
        approvals.value = emptyList()
        status.value = "Not connected"
    }
}
