package com.monish.jarvis

import com.monish.jarvis.core.network.PairPayload
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PairPayloadTest {

    @Test
    fun parsesTheQrTheLaptopShows() {
        val payload = PairPayload.parse(
            "jarvis://pair?host=192.168.1.20%3A7500&port=7500&code=123456" +
                "&name=Nothing%20Phone%202a%20Plus",
        )
        requireNotNull(payload)
        assertEquals("http://192.168.1.20:7500", payload.baseUrl)
        assertEquals("123456", payload.code)
        assertEquals("Nothing Phone 2a Plus", payload.name)
    }

    @Test
    fun fallsBackToTheDefaultPortAndName() {
        val payload = PairPayload.parse("jarvis://pair?host=laptop.local&code=987654")
        requireNotNull(payload)
        assertEquals("http://laptop.local:7500", payload.baseUrl)
        assertEquals("Phone", payload.name)
    }

    @Test
    fun rejectsForeignOrIncompleteCodes() {
        assertNull(PairPayload.parse("https://example.com/pair?code=123456"))
        assertNull(PairPayload.parse("jarvis://pair?host=192.168.1.2"))
        assertNull(PairPayload.parse("jarvis://pair?code=123456"))
        assertNull(PairPayload.parse("not a uri"))
    }

    @Test
    fun normalisesTheTypedAddress() {
        assertEquals("http://192.168.1.5:7500", PairPayload.normalizeBaseUrl("192.168.1.5:7500/"))
        assertEquals("https://jarvis.example", PairPayload.normalizeBaseUrl("https://jarvis.example/"))
        assertEquals("", PairPayload.normalizeBaseUrl("   "))
    }
}
