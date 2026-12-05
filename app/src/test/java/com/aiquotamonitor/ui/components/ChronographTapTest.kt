package com.aiquotamonitor.ui.components

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Locks the Chronograph tap model from issue #26: centre → All, ring → provider,
 * ring again within the focused provider → pool, selected pool again → All.
 */
class ChronographTapTest {

    private val claude5h = ChronoTapTarget.Ring(providerId = "claude", bucketId = "claude-5h")
    private val claudeWeekly = ChronoTapTarget.Ring(providerId = "claude", bucketId = "claude-weekly")
    private val openCodeRolling = ChronoTapTarget.Ring(providerId = "opencode_go", bucketId = "opencode-rolling")

    @Test
    fun centreAlwaysReturnsToAll() {
        val next = resolveChronographTap(ChronoTapTarget.Centre, selectedProviderId = "claude", selectedBucketId = "claude-5h")
        assertEquals(ChronoSelection(bucketId = null, providerId = null), next)
    }

    @Test
    fun ringTapFromAllSelectsProvider() {
        val next = resolveChronographTap(claude5h, selectedProviderId = null, selectedBucketId = null)
        assertEquals(ChronoSelection(bucketId = null, providerId = "claude"), next)
    }

    @Test
    fun ringTapNormalizesOpenCodeProviderId() {
        val next = resolveChronographTap(openCodeRolling, selectedProviderId = null, selectedBucketId = null)
        assertEquals("opencode", next.providerId)
    }

    @Test
    fun ringTapOnFocusedProviderDrillsIntoPool() {
        val next = resolveChronographTap(claudeWeekly, selectedProviderId = "claude", selectedBucketId = null)
        assertEquals(ChronoSelection(bucketId = "claude-weekly", providerId = null), next)
    }

    @Test
    fun ringTapOnSiblingPoolSwitchesPool() {
        val next = resolveChronographTap(claudeWeekly, selectedProviderId = "claude", selectedBucketId = "claude-5h")
        assertEquals(ChronoSelection(bucketId = "claude-weekly", providerId = null), next)
    }

    @Test
    fun ringTapOnOtherProviderSwitchesProvider() {
        val next = resolveChronographTap(openCodeRolling, selectedProviderId = "claude", selectedBucketId = "claude-5h")
        assertEquals(ChronoSelection(bucketId = null, providerId = "opencode"), next)
    }

    @Test
    fun tappingSelectedPoolAgainReturnsToAll() {
        val next = resolveChronographTap(claude5h, selectedProviderId = "claude", selectedBucketId = "claude-5h")
        assertEquals(ChronoSelection(bucketId = null, providerId = null), next)
    }

    /**
     * The original bug: the handler called onSelectBucket and then onSelectProvider(null),
     * and the dashboard's provider callback clears the bucket. Dispatch through callbacks
     * with the dashboard's exact semantics and check the pool survives.
     */
    @Test
    fun dispatchKeepsPoolSelectionWithDashboardCallbacks() {
        var bucket: String? = null
        var provider: String? = "claude"
        val onSelectBucket: (String?) -> Unit = { bucket = it; provider = null }
        val onSelectProvider: (String?) -> Unit = { bucket = null; provider = it }

        ChronoSelection(bucketId = "claude-weekly", providerId = null).dispatch(onSelectBucket, onSelectProvider)

        assertEquals("claude-weekly", bucket)
        assertNull(provider)
    }

    @Test
    fun dispatchSelectsProviderAndClearsPool() {
        var bucket: String? = "claude-5h"
        var provider: String? = null
        val onSelectBucket: (String?) -> Unit = { bucket = it; provider = null }
        val onSelectProvider: (String?) -> Unit = { bucket = null; provider = it }

        ChronoSelection(bucketId = null, providerId = "grok").dispatch(onSelectBucket, onSelectProvider)

        assertNull(bucket)
        assertEquals("grok", provider)
    }
}
