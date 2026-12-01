package com.heartbeacon.app.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class UpdaterTest {
    private val sha = "a".repeat(64)
    private fun rel(code: Int, file: String = "heart-beacon-3-0f0f0f0f.apk", s: String = sha) =
        """{"code":$code,"name":"0.3.0","file":"$file","sha256":"$s","extra":1}"""

    @Test fun offersOnlyANewerWellFormedRelease() {
        assertEquals(AppRelease(3, "0.3.0", "heart-beacon-3-0f0f0f0f.apk", sha), offerOf(rel(3), current = 2))
        assertNull(offerOf(rel(2), current = 2))                  // same version: nothing to do
        assertNull(offerOf(rel(1), current = 2))                  // never a downgrade
        assertNull(offerOf(rel(3, file = "../x.apk"), 2))         // the server's name rule, and an .apk
        assertNull(offerOf(rel(3, file = "heart.bin"), 2))
        assertNull(offerOf(rel(3, s = "ABC"), 2))                 // a real lowercase SHA-256
        assertNull(offerOf("<html>404</html>", 2))                // not JSON
    }
}
