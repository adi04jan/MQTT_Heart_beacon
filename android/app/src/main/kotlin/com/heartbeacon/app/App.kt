package com.heartbeacon.app

import android.app.Application
import android.content.Context
import androidx.datastore.preferences.preferencesDataStore
import com.heartbeacon.app.data.Creds
import com.heartbeacon.app.data.HeartRepo
import com.heartbeacon.app.data.RealRepo
import com.heartbeacon.app.data.Sealer
import com.heartbeacon.app.data.SettingsStore
import com.heartbeacon.app.data.Updater
import com.heartbeacon.app.link.BeaconService
import com.heartbeacon.app.link.Tls
import kotlinx.coroutines.MainScope

private val Context.credStore by preferencesDataStore("creds")

/** Manual DI, as in the reference app: the graph is these fields. */
class App : Application() {
    val scope = MainScope()
    val settings by lazy { SettingsStore(this) }

    /** The real repo; debug builds may swap in a FakeRepo for screenshots (MainActivity). */
    lateinit var repo: HeartRepo

    /** False while RealRepo is still being built in onCreate (its init signs in): nothing may read [repo] yet. */
    val repoReady: Boolean get() = ::repo.isInitialized

    /** In-app update from the home server (D8 O1): the logged-in server, else this build's default. */
    lateinit var updater: Updater

    override fun onCreate() {
        super.onCreate()
        BeaconService.channels(this)
        val tls = Tls.pinned(assets.open("hb_ca.pem"))
        repo = RealRepo(this, scope, settings, Creds(credStore, Sealer.keystore()), tls)
        updater = Updater(this, tls) { (repo as? RealRepo)?.host ?: BuildConfig.DEFAULT_HOST }
    }
}
