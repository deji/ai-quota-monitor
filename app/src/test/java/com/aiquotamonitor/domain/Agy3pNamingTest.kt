package com.aiquotamonitor.domain

import com.aiquotamonitor.data.local.SeedData
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/**
 * Issue #26: Antigravity's third-party pools read "AGY 3P" everywhere, so they
 * can't be confused with the first-class Claude provider.
 */
class Agy3pNamingTest {

    private val agy = SeedData.createSeedSnapshot().providers.first { it.id == "agy" }
    private val threeP = agy.buckets.filter { it.id.startsWith("3p-") }

    @Test
    fun agy3pWideRowLabelsSayAgy3p() {
        assertEquals("AGY 3P 5h", threeP.first { it.id == "3p-5h" }.shortWideRowLabel())
        assertEquals("AGY 3P 7d", threeP.first { it.id == "3p-weekly" }.shortWideRowLabel())
    }

    @Test
    fun noAgyBucketTextMentionsClaude() {
        agy.buckets.forEach { bucket ->
            listOf(bucket.label, bucket.group, bucket.shortWideRowLabel(), bucket.shortHeaderLabel())
                .forEach { text -> assertFalse("${bucket.id}: \"$text\"", text.contains("Claude")) }
        }
    }
}
