package com.aiquotamonitor.domain

import com.aiquotamonitor.data.local.InMemorySharedPreferences
import com.aiquotamonitor.data.local.PreferencesStore
import com.aiquotamonitor.data.local.SeedData
import com.aiquotamonitor.domain.model.ProviderQuota
import com.aiquotamonitor.domain.model.QuotaBucket
import com.aiquotamonitor.domain.model.QuotaSnapshot
import com.aiquotamonitor.ui.components.formatStaleSyncHint
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ClaudeProviderWidgetTest {

    @Test
    fun testWideProviderGroupsPlaceClaudeFourthBeforeCustomProviders() {
        val base = SeedData.createSeedSnapshot()
        val withCustom = base.copy(
            providers = listOf(
                base.providers.first { it.id == "claude" },
                ProviderQuota(
                    id = "custom",
                    displayName = "Custom Vendor",
                    subtitle = "Extra",
                    status = "ok",
                    buckets = listOf(
                        QuotaBucket(
                            id = "custom-1",
                            group = "Custom",
                            label = "Custom 1",
                            windowType = "rolling",
                            windowDurationHours = 12,
                            remainingPercent = 80.0,
                            usedPercent = 20.0
                        )
                    )
                ),
                base.providers.first { it.id == "grok" },
                base.providers.first { it.id == "agy" },
                base.providers.first { it.id == "opencode_go" }
            )
        )

        val groups = withCustom.resolveWideProviderGroups(PreferencesStore.DEFAULT_HIDDEN_BUCKET_IDS)
        assertEquals(
            listOf("ANTIGRAVITY", "OPENCODE GO", "GROK", "CLAUDE", "CUSTOM VENDOR"),
            groups.map { it.title }
        )
        val claudeGroup = groups[3]
        assertEquals(listOf("claude-5h", "claude-weekly"), claudeGroup.items.map { it.id })
        assertEquals("CLAUDE", claudeGroup.items[0].categoryLabel)
        assertEquals("Claude 5h", claudeGroup.items[0].shortWideRowLabel)
        assertEquals("Claude 7d", claudeGroup.items[1].shortWideRowLabel)
    }

    @Test
    fun testCompactWidgetCanPinClaudeBucketsAndFourProvidersEachGetACell() {
        val snapshot = SeedData.createSeedSnapshot()
        val defaultQuad = snapshot.resolveCompactCriticalBuckets(
            hiddenBucketIds = PreferencesStore.DEFAULT_HIDDEN_BUCKET_IDS
        )
        assertEquals(4, defaultQuad.size)
        assertTrue(defaultQuad.any { it.categoryLabel == "CLAUDE" })

        val pinned5h = snapshot.resolveCompactCriticalBuckets(
            hiddenBucketIds = PreferencesStore.DEFAULT_HIDDEN_BUCKET_IDS,
            compactBucketId = "claude-5h"
        )
        assertEquals("claude-5h", pinned5h.first().id)
        assertEquals("CLAUDE", pinned5h.first().shortHeaderLabel)
        assertEquals("5h Roll", pinned5h.first().shortWindowLabel)

        val pinned7d = snapshot.resolveCompactCriticalBuckets(
            hiddenBucketIds = PreferencesStore.DEFAULT_HIDDEN_BUCKET_IDS,
            compactBucketId = "claude-weekly"
        )
        assertEquals("claude-weekly", pinned7d.first().id)
        assertEquals("CLAUDE", pinned7d.first().shortHeaderLabel)
        assertEquals("7d Wk", pinned7d.first().shortWindowLabel)

        val prefs = PreferencesStore(sharedPreferences = InMemorySharedPreferences())
        prefs.saveCompactWidgetBucketId("claude-5h")
        assertEquals("claude-5h", prefs.getCompactWidgetBucketId())
        prefs.saveCompactWidgetBucketId("claude-weekly")
        assertEquals("claude-weekly", prefs.getCompactWidgetBucketId())
    }

    @Test
    fun testStaleSyncHintFormatsRelativeTime() {
        val now = 1_700_000_000_000L
        assertEquals("stale · synced unknown", formatStaleSyncHint(null, now))
        assertEquals("stale · synced unknown", formatStaleSyncHint("invalid", now))
        assertEquals(
            "stale · synced 45m ago",
            formatStaleSyncHint(java.time.Instant.ofEpochMilli(now - 45 * 60_000L).toString(), now)
        )
        assertEquals(
            "stale · synced 2h ago",
            formatStaleSyncHint(java.time.Instant.ofEpochMilli(now - 2 * 3600_000L).toString(), now)
        )
    }
}
