package com.heartbeacon.app.data

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.provider.Settings
import android.util.Log
import com.heartbeacon.app.BuildConfig
import com.heartbeacon.app.link.Tls
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.io.IOException
import java.net.URL
import java.security.MessageDigest
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLSocketFactory

/**
 * In-app update (checklist D8 O1, user 2026-11-30: "update the apk over OTA no adb"). The home server's
 * `/fw/app.json` names the newest APK (`android/publish_apk.py` writes both); the app offers it when its versionCode is
 * higher, downloads it over the pinned TLS, checks its SHA-256 while streaming it into a PackageInstaller session, and
 * Android shows its own confirm dialog. Same debug key as the installed app, so it updates in place.
 */
data class AppRelease(val code: Int, val name: String, val file: String, val sha256: String)

private val FILE = Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,95}\\.apk")
private val SHA = Regex("[0-9a-f]{64}")
/** The release to offer: well formed and newer than [current], else null. Parsed by hand, like Wire.kt. */
fun offerOf(text: String, current: Int): AppRelease? = runCatching {
    val o = Json.parseToJsonElement(text).jsonObject
    fun str(k: String) = o.getValue(k).jsonPrimitive.content
    AppRelease(o.getValue("code").jsonPrimitive.int, str("name"), str("file"), str("sha256"))
}.getOrNull()?.takeIf { it.code > current && FILE.matches(it.file) && SHA.matches(it.sha256) }

class Updater(private val ctx: Context, private val tls: SSLSocketFactory, private val host: () -> String) {

    /** The newer release on the server, or null (none, unreachable, or malformed). */
    suspend fun check(): AppRelease? = withContext(Dispatchers.IO) {
        runCatching {
            val c = open("/fw/app.json")
            try {
                offerOf(c.inputStream.use { it.readBytes().decodeToString() }, BuildConfig.VERSION_CODE)
            } finally {
                c.disconnect()
            }
        }.getOrNull()
    }

    /** Null once Android has the APK (its confirm dialog follows), else a sentence for the user. */
    suspend fun install(r: AppRelease): String? = withContext(Dispatchers.IO) {
        if (!ctx.packageManager.canRequestPackageInstalls()) {
            ctx.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return@withContext "Allow installs from Heart Beacon, then tap Install again."
        }
        val pi = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(ctx.packageName)
        val id = pi.createSession(params)
        val s = pi.openSession(id)
        try {
            val md = MessageDigest.getInstance("SHA-256")
            val c = open("/fw/${r.file}")
            try {
                c.inputStream.use { inp ->
                    s.openWrite("app.apk", 0, c.contentLengthLong).use { out ->
                        val buf = ByteArray(64 * 1024)
                        while (true) {
                            val n = inp.read(buf)
                            if (n < 0) break
                            md.update(buf, 0, n)
                            out.write(buf, 0, n)
                        }
                        s.fsync(out)
                    }
                }
            } finally {
                c.disconnect()
            }
            if (md.digest().joinToString("") { "%02x".format(it) } != r.sha256) {
                s.abandon()
                return@withContext "The download was damaged. Try again."
            }
            val done = PendingIntent.getBroadcast(ctx, id, Intent(ctx, UpdateReceiver::class.java),
                PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            s.commit(done.intentSender)
            null
        } catch (e: Exception) {
            Log.w(TAG, "update", e)
            runCatching { s.abandon() }
            "Update failed: ${e.message ?: e.javaClass.simpleName}."
        } finally {
            s.close()
        }
    }

    private fun open(path: String): HttpsURLConnection =
        (URL(HttpApi.baseUrl(host()) + path).openConnection() as HttpsURLConnection).apply {
            sslSocketFactory = tls
            hostnameVerifier = Tls.host
            connectTimeout = 15_000
            readTimeout = 60_000
            useCaches = false
            if (responseCode != 200) throw IOException("HTTP $responseCode for $path")
        }

    companion object {
        const val TAG = "Updater"
    }
}

/** PackageInstaller's answer: Android's confirm dialog when it needs the user, else just a log line. */
class UpdateReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, i: Intent) {
        when (i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION ->
                i.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                    ?.let { ctx.startActivity(it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            PackageInstaller.STATUS_SUCCESS -> Log.i(Updater.TAG, "installed")
            else -> Log.w(Updater.TAG, "install: ${i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}")
        }
    }
}
