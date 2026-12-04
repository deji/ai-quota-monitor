package com.aiquotamonitor.data.remote

import com.aiquotamonitor.data.repository.SyncSettings
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class CollectorEndpointSelectorTest {

    private val tailscaleUrl = "http://100.115.92.2:8741"
    private val lanUrl = "http://192.168.1.20:8741"

    @Test
    fun defaultOrderIsTailscaleThenLan() {
        val candidates = CollectorEndpointSelector.candidates(
            SyncSettings(tailscaleUrl = tailscaleUrl, lanUrl = lanUrl)
        )

        assertEquals(listOf(CollectorPath.TAILSCALE, CollectorPath.LAN), candidates.map { it.path })
        assertEquals(listOf(CollectorAuth.BEARER, CollectorAuth.SIGNED), candidates.map { it.auth })
        assertEquals(listOf(tailscaleUrl, lanUrl), candidates.map { it.baseUrl })
    }

    @Test
    fun lastGoodLanIsTriedFirst() {
        val candidates = CollectorEndpointSelector.candidates(
            SyncSettings(tailscaleUrl = tailscaleUrl, lanUrl = lanUrl),
            lastGood = CollectorPath.LAN
        )

        assertEquals(listOf(CollectorPath.LAN, CollectorPath.TAILSCALE), candidates.map { it.path })
        assertEquals(CollectorAuth.SIGNED, candidates.first().auth)
    }

    @Test
    fun lastGoodTailscaleStaysFirst() {
        val candidates = CollectorEndpointSelector.candidates(
            SyncSettings(tailscaleUrl = tailscaleUrl, lanUrl = lanUrl),
            lastGood = CollectorPath.TAILSCALE
        )

        assertEquals(listOf(CollectorPath.TAILSCALE, CollectorPath.LAN), candidates.map { it.path })
    }

    @Test
    fun onlyConfiguredPathsAreReturned() {
        val lanOnly = CollectorEndpointSelector.candidates(
            SyncSettings(lanUrl = lanUrl),
            lastGood = CollectorPath.TAILSCALE
        )
        assertEquals(listOf(CollectorPath.LAN), lanOnly.map { it.path })
        assertEquals(CollectorAuth.SIGNED, lanOnly.single().auth)

        val tailscaleOnly = CollectorEndpointSelector.candidates(
            SyncSettings(tailscaleUrl = tailscaleUrl),
            lastGood = CollectorPath.LAN
        )
        assertEquals(listOf(CollectorPath.TAILSCALE), tailscaleOnly.map { it.path })
        assertEquals(CollectorAuth.BEARER, tailscaleOnly.single().auth)
    }

    @Test
    fun noConfiguredCollectorYieldsNoCandidates() {
        assertTrue(
            CollectorEndpointSelector.candidates(SyncSettings(), lastGood = CollectorPath.LAN).isEmpty()
        )
        assertTrue(
            CollectorEndpointSelector.candidates(
                SyncSettings(gistId = "gist_123", gistAesKey = "key_123")
            ).isEmpty()
        )
    }

    @Test
    fun urlsAreTrimmed() {
        val candidates = CollectorEndpointSelector.candidates(
            SyncSettings(tailscaleUrl = "  $tailscaleUrl  ", lanUrl = "\t$lanUrl\n")
        )
        assertEquals(listOf(tailscaleUrl, lanUrl), candidates.map { it.baseUrl })
    }
}
