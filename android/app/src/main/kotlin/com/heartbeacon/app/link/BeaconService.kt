package com.heartbeacon.app.link

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.bluetooth.BluetoothAdapter
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.util.Log
import androidx.lifecycle.LifecycleService
import com.heartbeacon.app.App
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import com.heartbeacon.app.MainActivity
import com.heartbeacon.app.R
import com.heartbeacon.app.data.Mood
import com.heartbeacon.app.data.RealRepo
import com.heartbeacon.core.StartGate

/**
 * The always-on `connectedDevice` foreground service. It keeps the process alive and asks the repo to
 * hold the one autoConnect GATT open ([RealRepo.host]); the MQTT session and :core's relay live in the
 * repo's [com.heartbeacon.app.link.Link], so hearts also work with no beacon and no service.
 */
class BeaconService : LifecycleService() {
    private val repo get() = (application as App).repo as? RealRepo

    override fun onCreate() {
        super.onCreate()
        // A paired beacon (CDM + Bluetooth): connected device. Always remote messaging too, which needs no Bluetooth,
        // so a phone without a beacon keeps its server link with the app closed (user, 2026-11-30: no notifications
        // until the app was opened again; start() used to require a paired beacon).
        val bt = Cdm.isAssociated(this) &&
            checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED
        val type = ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING or
            (if (bt) ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE else 0)
        startForeground(NOTE_ID, linkNote(if (bt) "Connected to your beacon" else "Listening for hearts"), type)
        registerReceiver(btState, IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED))
        lifecycleScope.launch { shareLocation() }
        if (repo?.host(true) != true) {
            // No beacon (yet): still keep the process, so the partner's hearts arrive as notifications (review I1).
            if (repo?.signedIn == true) {
                getSystemService(NotificationManager::class.java).notify(NOTE_ID, linkNote("Listening for hearts"))
            } else {
                Log.i(TAG, "not signed in; stopping")
                stopSelf()
            }
        }
    }

    /** One fix every 10 min while "Share location" is on and Android allows it all the time (Locator). */
    private suspend fun shareLocation() {
        val app = application as App
        while (true) {
            if (app.settings.flow.first().shareLocation && Locator.permitted(this) && repo?.signedIn == true) {
                Locator.fix(this)?.let { repo?.shareLocation(it.latitude, it.longitude, it.accuracy.toDouble()) }
            }
            delay(Locator.PERIOD_MS)
        }
    }

    /** Bluetooth off kills the GATT object; recreate it when the adapter is back (plan, Connection row). */
    private val btState = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            when (i.getIntExtra(BluetoothAdapter.EXTRA_STATE, -1)) {
                BluetoothAdapter.STATE_OFF -> repo?.host(false)
                BluetoothAdapter.STATE_ON -> repo?.host(true)
            }
        }
    }

    override fun onDestroy() {
        unregisterReceiver(btState)
        repo?.host(false)
        gate.stopped()
        super.onDestroy()
    }

    private fun linkNote(text: String): Notification = Notification.Builder(this, CH_LINK)
        .setSmallIcon(R.drawable.ic_heart)
        .setContentTitle("Heart Beacon")
        .setContentText(text)
        .setContentIntent(openApp(this))
        .setOngoing(true)
        .build()

    companion object {
        private const val TAG = "BeaconService"
        private const val NOTE_ID = 1
        const val CH_LINK = "link"
        const val CH_MOODS = "moods"

        private val gate = StartGate()

        /** "Asha sent a Heart". The caller has checked the user's per-kind switch. */
        fun notifyMood(ctx: Context, id: String, from: String, mood: Mood) {
            if (ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
            val word = mood.name.lowercase().replaceFirstChar { it.uppercase() }
            val title = when (mood) {
                Mood.CUSTOM -> "$from sent their colour"
                Mood.TOGETHER -> "$from wants to breathe together"
                else -> "$from sent a${if (mood == Mood.ANNOY) "n" else ""} $word"
            }
            val note = id.hashCode()
            ctx.getSystemService(NotificationManager::class.java).notify(
                note,
                Notification.Builder(ctx, CH_MOODS)
                    .setSmallIcon(R.drawable.ic_heart)
                    .setContentTitle(title)
                    .setContentIntent(openApp(ctx))
                    .setAutoCancel(true)
                    // Review I8: answer without opening the app.
                    .addAction(reply(ctx, note, if (mood == Mood.TOGETHER) Mood.TOGETHER else Mood.HEART))
                    .addAction(reply(ctx, note, Mood.SORRY))
                    .build(),
            )
        }

        private fun reply(ctx: Context, note: Int, mood: Mood): Notification.Action {
            val label = when (mood) { Mood.TOGETHER -> "Together"; Mood.SORRY -> "Sorry"; else -> "Heart" }
            val pi = PendingIntent.getBroadcast(
                ctx, note * 8 + mood.ordinal,
                Intent(ctx, ReplyReceiver::class.java).putExtra(ReplyReceiver.MOOD, mood.wire).putExtra(ReplyReceiver.NOTE, note),
                PendingIntent.FLAG_IMMUTABLE,
            )
            return Notification.Action.Builder(null, label, pi).build()
        }

        /** "Aditya's heart is running low (12 %)": another member's beacon (`batt`, review I10). */
        fun notifyBatt(ctx: Context, name: String, pct: Int) {
            if (ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
            ctx.getSystemService(NotificationManager::class.java).notify(
                "batt:$name".hashCode(),
                Notification.Builder(ctx, CH_MOODS)
                    .setSmallIcon(R.drawable.ic_heart)
                    .setContentTitle("$name's heart is running low ($pct %)")
                    .setContentText("A charge keeps your hearts reaching it.")
                    .setContentIntent(openApp(ctx))
                    .setAutoCancel(true)
                    .build(),
            )
        }

        private fun openApp(ctx: Context) = PendingIntent.getActivity(
            ctx, 0, Intent(ctx, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )

        fun channels(ctx: Context) {
            ctx.getSystemService(NotificationManager::class.java).createNotificationChannels(
                listOf(
                    NotificationChannel(CH_LINK, "Beacon link", NotificationManager.IMPORTANCE_LOW).apply {
                        description = "Keeps the connection to your beacon open"
                    },
                    NotificationChannel(CH_MOODS, "Hearts", NotificationManager.IMPORTANCE_HIGH),
                ),
            )
        }

        /**
         * Single-flight start from app open, boot, package update and presence callbacks. Needs a beacon
         * association and BLUETOOTH_CONNECT (the connectedDevice type requires it).
         */
        fun start(ctx: Context) {
            // 0.4.0 crashed every signed-in cold start here: RealRepo's init called this before App.repo was set.
            val app = ctx.applicationContext as? App ?: return
            if (!app.repoReady || (app.repo as? RealRepo)?.signedIn != true) return  // nothing to listen for (yet)
            if (!gate.claim()) return
            runCatching { ctx.startForegroundService(Intent(ctx, BeaconService::class.java)) }
                .onFailure {
                    Log.w(TAG, "start refused", it)
                    gate.stopped()
                }
        }
    }
}
