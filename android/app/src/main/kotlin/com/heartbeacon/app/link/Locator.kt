package com.heartbeacon.app.link

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.location.LocationRequest
import android.os.CancellationSignal
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.resume

/**
 * Location sharing (user, 2026-11-30: the server should know when both phones are within 50 m; server only for now,
 * on for both by default, sampled in the background). BeaconService takes one fix every [PERIOD_MS] while the
 * "Share location" setting is on and Android allows location "all the time"; RealRepo hands it to the server, which
 * keeps only the latest (server/hb_server/near.py) and never sends it to another phone.
 */
object Locator {
    const val PERIOD_MS = 10 * 60_000L
    private const val FIX_MS = 60_000L

    fun permitted(ctx: Context): Boolean =
        ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED &&
            ctx.checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION) == PackageManager.PERMISSION_GRANTED

    /**
     * One high-accuracy fix (50 m needs GPS-class accuracy), or null after [FIX_MS]. ponytail: a background app gets
     * a few fixes an hour, so 10 min may stretch to 15-30; a `location` foreground-service type if that matters.
     */
    @SuppressLint("MissingPermission")  // the caller checks permitted()
    suspend fun fix(ctx: Context): Location? = withTimeoutOrNull(FIX_MS) {
        val lm = ctx.getSystemService(LocationManager::class.java)
        val provider = if (lm.hasProvider(LocationManager.FUSED_PROVIDER)) LocationManager.FUSED_PROVIDER
        else LocationManager.GPS_PROVIDER
        val req = LocationRequest.Builder(0).setQuality(LocationRequest.QUALITY_HIGH_ACCURACY)
            .setDurationMillis(FIX_MS - 5_000).build()
        suspendCancellableCoroutine { cont ->
            val cancel = CancellationSignal()
            cont.invokeOnCancellation { cancel.cancel() }
            lm.getCurrentLocation(provider, req, cancel, ctx.mainExecutor) { loc -> if (cont.isActive) cont.resume(loc) }
        }
    }
}
