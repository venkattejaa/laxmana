package app.laxmana

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.IBinder
import org.json.JSONObject
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection
import kotlin.concurrent.thread

/** Keeps the live link to the laptop open so approval requests reach the phone. */
class LinkService : Service() {
    @Volatile private var stopped = false
    @Volatile private var connection: HttpsURLConnection? = null
    private var worker: Thread? = null
    private val again = Semaphore(0) // ends a wait early: another network, or you opened the app
    private val networks by lazy { getSystemService(ConnectivityManager::class.java) }
    private val watch = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) = again.release()
        override fun onLost(network: Network) = drop() // or it would wait 40 seconds before it notices
    }
    private val manager by lazy { getSystemService(NotificationManager::class.java) }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        manager.createNotificationChannel(
            NotificationChannel("link", "Laptop link", NotificationManager.IMPORTANCE_LOW))
        manager.createNotificationChannel(
            NotificationChannel("approval", "Approval requests", NotificationManager.IMPORTANCE_HIGH))
        Voice.start(this)
        networks.registerDefaultNetworkCallback(watch)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val notification = build("link", "Linked to your laptop", "Approval requests will show here").setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(1, notification)
        }
        if (Hub.account.value == null) Hub.account.value = AccountStore(this).load()
        if (Hub.account.value == null) stopSelf()
        else if (worker == null) worker = thread(name = "laxmana-link") { loop() }
        else again.release()
        return START_STICKY
    }

    private fun loop() {
        var tries = 0
        while (!stopped) {
            val api = Hub.api() ?: break
            try {
                Hub.status.value = "Connecting…"
                api.events(
                    onOpen = { connection = it },
                    onReady = {
                        tries = 0
                        Hub.reload(api)
                        Hub.status.value = "Connected"
                        Hub.online.value = true
                        Hub.approvals.value.forEach(::alert)
                    },
                    onEvent = ::handle,
                )
                Hub.status.value = "Disconnected, retrying"
            } catch (e: ApiError) {
                Hub.online.value = false
                if (e.status == 401) {
                    Hub.status.value = "This phone was removed. Pair it again."
                    stopSelf()
                    break
                }
                Hub.status.value = e.message ?: "Error"
            } catch (e: Exception) {
                Hub.status.value = "Can't reach the laptop, retrying"
                Hub.place++
            }
            Hub.online.value = false
            tries++
            // Away from home there is nothing to find, so it asks less and less often. That saves the battery.
            val wait = if (Voice.visible) 3 else minOf(60, 3 * tries)
            again.drainPermits()
            try { again.tryAcquire(wait.toLong(), TimeUnit.SECONDS) } catch (e: InterruptedException) { break }
        }
    }

    private fun handle(e: JSONObject) {
        Hub.onEvent(e)
        when (e.getString("type")) {
            "approval" -> alert(Approval.from(e.getJSONObject("approval")))
            "notice" -> if (e.optBoolean("alert")) manager.notify("notice", 3,
                build("approval", "Laxmana", e.getString("detail")).setAutoCancel(true).build())
            "approval_closed" -> manager.cancel(e.getString("id"), 2)
        }
    }

    // The notification has no Allow button: you have to open the app and see the full command first.
    private fun alert(a: Approval) = manager.notify(a.id, 2,
        build("approval", "Laxmana needs your approval", "It wants to ${words(a.tool)}").setAutoCancel(true).build())

    private fun build(channel: String, title: String, text: String): Notification.Builder {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, channel).setSmallIcon(R.drawable.ic_laxmana)
            .setContentTitle(title).setContentText(text).setContentIntent(open)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
    }

    override fun onDestroy() {
        stopped = true
        networks.unregisterNetworkCallback(watch)
        worker?.interrupt()
        drop()
        super.onDestroy()
    }

    /** Closing a socket is network work, which Android forbids on the main thread. */
    private fun drop() {
        connection?.let { c -> thread { c.disconnect() } }
    }
}
