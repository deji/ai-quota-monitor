package com.aiquotamonitor.domain

import com.aiquotamonitor.data.local.SeedData
import com.aiquotamonitor.domain.calculator.ActivityAggregator
import com.aiquotamonitor.domain.calculator.formatActivityCallout
import com.aiquotamonitor.domain.model.ActivityBin
import com.aiquotamonitor.domain.model.ActivityRange
import com.aiquotamonitor.domain.model.ActivitySummary
import com.aiquotamonitor.domain.model.ActivityViewMode
import com.aiquotamonitor.domain.model.HistoryPoint
import com.aiquotamonitor.domain.model.ProviderQuota
import com.aiquotamonitor.domain.model.QuotaBucket
import com.aiquotamonitor.domain.model.QuotaSnapshot
import com.aiquotamonitor.domain.model.defaultViewMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.roundToInt

class ActivityAggregatorTest {

    @Test
    fun testRangeDefaultViewModeIsTheWildcardHybrid() {
        assertEquals(ActivityViewMode.LED_SPECTRUM, ActivityRange.H5.defaultViewMode())
        assertEquals(ActivityViewMode.LED_SPECTRUM, ActivityRange.H24.defaultViewMode())
        assertEquals(ActivityViewMode.GITHUB_QUILT, ActivityRange.D7.defaultViewMode())
        assertEquals(ActivityViewMode.GITHUB_QUILT, ActivityRange.D30.defaultViewMode())
    }

    @Test
    fun testAllFourSeedWindowsProduceCells() {
        val snapshot = SeedData.createSeedSnapshot()
        val expected = mapOf(
            ActivityRange.H5 to 20,
            ActivityRange.H24 to 24,
            ActivityRange.D7 to 28,
            ActivityRange.D30 to 35
        )

        expected.forEach { (range, count) ->
            val board = ActivityAggregator.aggregate(snapshot, range)
            assertEquals("$range cell count", count, board.cells.size)
            assertTrue("$range has seed activity", board.hasData)
            assertTrue("$range active cells", board.activeCount > 0)
            assertTrue("$range peak delta", board.peakDelta > 0.0)
        }
    }

    @Test
    fun testAllProviderVsSingleWedgeVsProviderFiltering() {
        val snapshot = snapshotWith(activityWithFirstBin())

        val all = ActivityAggregator.aggregate(snapshot, ActivityRange.H5)
        assertEquals(9.0, all.cells.first().totalDelta, 0.001)
        assertEquals(5.0, all.cells.first().agyDelta, 0.001)
        assertEquals(3.0, all.cells.first().openCodeDelta, 0.001)
        assertEquals(1.0, all.cells.first().grokDelta, 0.001)

        val selectedWedge = ActivityAggregator.aggregate(
            snapshot,
            ActivityRange.H5,
            selectedBucketId = "gemini-5h"
        )
        assertEquals(5.0, selectedWedge.cells.first().totalDelta, 0.001)
        assertEquals(0.0, selectedWedge.cells.first().openCodeDelta, 0.001)
        assertEquals("agy", selectedWedge.cells.first().dominantProviderId)

        val provider = ActivityAggregator.aggregate(
            snapshot,
            ActivityRange.H5,
            selectedProviderId = "opencode_go"
        )
        assertEquals(3.0, provider.cells.first().totalDelta, 0.001)
        assertEquals(0.0, provider.cells.first().agyDelta, 0.001)
        assertEquals("opencode", provider.cells.first().dominantProviderId)
    }

    @Test
    fun testHiddenBucketsAreExcluded() {
        val snapshot = snapshotWith(activityWithFirstBin())
        val board = ActivityAggregator.aggregate(
            snapshot,
            ActivityRange.H5,
            hiddenBucketIds = setOf("gemini-5h")
        )

        assertEquals(4.0, board.cells.first().totalDelta, 0.001)
        assertEquals(0.0, board.cells.first().agyDelta, 0.001)
    }

    @Test
    fun testIntensityAndLedDotsStayWithinBounds() {
        val snapshot = SeedData.createSeedSnapshot()
        ActivityRange.values().forEach { range ->
            ActivityAggregator.aggregate(snapshot, range).cells.forEach { cell ->
                assertTrue("intensity 0..4 for $range", cell.intensityLevel in 0..4)
                val dots = cell.agyDots + cell.openCodeDots + cell.grokDots + cell.claudeDots
                assertTrue("dots <= 10 for $range", dots <= 10)
                if (cell.totalDelta > 0.0) {
                    assertTrue("active cells light a dot for $range", dots > 0)
                }
            }
        }
    }

    @Test
    fun testClaudeLaneAggregatesDeltasAndLedDots() {
        val base = snapshotWith(
            ActivitySummary(
                window5h = listOf(
                    ActivityBin(
                        startAt = "2026-11-18T07:00:00Z",
                        endAt = "2026-11-18T07:15:00Z",
                        deltas = mapOf(
                            "gemini-5h" to 2.0,
                            "claude-5h" to 6.0,
                            "claude-weekly" to 1.5
                        )
                    )
                )
            )
        )
        val withClaude = base.copy(
            providers = base.providers + ProviderQuota(
                id = "claude",
                displayName = "Claude",
                subtitle = "5h & Weekly (via T3 Code)",
                status = "ok",
                buckets = listOf(
                    bucket("claude-5h", "Claude 5h"),
                    bucket("claude-weekly", "Claude 7d")
                )
            )
        )

        val all = ActivityAggregator.aggregate(withClaude, ActivityRange.H5)
        val cell = all.cells.single()
        assertEquals(9.5, cell.totalDelta, 0.001)
        assertEquals(7.5, cell.claudeDelta, 0.001)
        assertTrue(cell.claudeDots > 0)
        assertEquals("claude", cell.dominantProviderId)

        val claudeOnly = ActivityAggregator.aggregate(
            withClaude,
            ActivityRange.H5,
            selectedProviderId = "claude"
        )
        assertEquals(7.5, claudeOnly.cells.single().totalDelta, 0.001)
        assertEquals("claude", claudeOnly.cells.single().dominantProviderId)

        val fiveHourOnly = ActivityAggregator.aggregate(
            withClaude,
            ActivityRange.H5,
            selectedBucketId = "claude-5h"
        )
        assertEquals(6.0, fiveHourOnly.cells.single().totalDelta, 0.001)
    }

    @Test
    fun testWallHitAndResetFlagsFollowSelectedScope() {
        val snapshot = snapshotWith(activityWithFirstBin())

        val selected = ActivityAggregator.aggregate(
            snapshot,
            ActivityRange.H5,
            selectedBucketId = "gemini-5h"
        )
        assertTrue(selected.cells.first().hasWallHit)
        assertTrue(selected.cells.first().hasReset)

        val hidden = ActivityAggregator.aggregate(
            snapshot,
            ActivityRange.H5,
            hiddenBucketIds = setOf("gemini-5h")
        )
        assertFalse(hidden.cells.first().hasWallHit)
        assertFalse(hidden.cells.first().hasReset)
    }

    @Test
    fun testDefaultSelectedIndexPointsAtPeakCell() {
        val bins = List(4) { index ->
            ActivityBin(
                startAt = "2026-11-18T0${index}:00:00Z",
                endAt = "2026-11-18T0${index + 1}:00:00Z",
                deltas = when (index) {
                    1 -> mapOf("gemini-5h" to 6.0)
                    3 -> mapOf("gemini-5h" to 14.0)
                    else -> emptyMap()
                }
            )
        }
        val snapshot = snapshotWith(
            ActivitySummary(window5h = bins)
        )

        val board = ActivityAggregator.aggregate(snapshot, ActivityRange.H5)
        assertEquals(3, board.defaultSelectedIndex)
        assertEquals(14.0, board.cells[board.defaultSelectedIndex].totalDelta, 0.001)
    }

    @Test
    fun testLegacyNullActivityFallsBackToHistory() {
        val history = listOf(
            HistoryPoint("2026-11-18T10:00:00Z", mapOf("gemini-5h" to 100.0)),
            HistoryPoint("2026-11-18T11:00:00Z", mapOf("gemini-5h" to 80.0)),
            HistoryPoint("2026-11-18T12:00:00Z", mapOf("gemini-5h" to 70.0))
        )
        val snapshot = snapshotWith(activity = null, history = history)

        val board = ActivityAggregator.aggregate(snapshot, ActivityRange.H5)
        assertEquals(2, board.cells.size)
        assertTrue(board.hasData)
        assertEquals(20.0, board.cells[0].totalDelta, 0.001)
        assertEquals(10.0, board.cells[1].totalDelta, 0.001)
    }

    @Test
    fun testMissingActivityAndHistoryIsAnHonestEmptyState() {
        val snapshot = snapshotWith(
            activity = ActivitySummary(),
            history = emptyList()
        )

        val board = ActivityAggregator.aggregate(snapshot, ActivityRange.D30)
        assertTrue(board.cells.isEmpty())
        assertFalse(board.hasData)
    }

    @Test
    fun test7dPeriodLabelsUseStartHourNotBinIndex() {
        val bins = listOf(
            ActivityBin("2026-11-18T12:00:00Z", "2026-11-18T18:00:00Z", deltas = mapOf("gemini-5h" to 5.0)),
            ActivityBin("2026-11-18T18:00:00Z", "2026-11-19T00:00:00Z", deltas = mapOf("gemini-5h" to 4.0)),
            ActivityBin("2026-11-19T00:00:00Z", "2026-11-19T06:00:00Z", deltas = mapOf("gemini-5h" to 3.0)),
            ActivityBin("2026-11-19T06:00:00Z", "2026-11-19T12:00:00Z", deltas = mapOf("gemini-5h" to 2.0))
        )
        val board = ActivityAggregator.aggregate(
            snapshot = snapshotWith(ActivitySummary(window7d = bins)),
            range = ActivityRange.D7,
            zone = java.time.ZoneOffset.UTC
        )
        assertEquals(listOf("PM", "Eve", "Night", "AM"), board.cells.map { it.shortLabel })
        assertEquals("Wed · PM", board.cells[0].tooltipDateLabel)
    }

    @Test
    fun test30dLabelsStayUtcMondayAlignedInWesternTimezones() {
        val mondayBin = ActivityBin(
            startAt = "2026-11-16T00:00:00Z",
            endAt = "2026-11-17T00:00:00Z",
            deltas = mapOf("gemini-5h" to 8.0)
        )
        val board = ActivityAggregator.aggregate(
            snapshot = snapshotWith(ActivitySummary(window30d = listOf(mondayBin))),
            range = ActivityRange.D30,
            zone = java.time.ZoneId.of("America/Los_Angeles")
        )
        assertEquals("Nov 16", board.cells.single().shortLabel)
        assertEquals("Mon Nov 16", board.cells.single().tooltipDateLabel)
        assertEquals("Nov 16", board.cells.single().axisLabel)
    }

    @Test
    fun testDotsAreProportionalToTotalAndSumAcrossProviders() {
        val bins = listOf(
            ActivityBin(
                startAt = "2026-11-18T07:00:00Z",
                endAt = "2026-11-18T07:15:00Z",
                deltas = mapOf("gemini-5h" to 100.0)
            ),
            ActivityBin(
                startAt = "2026-11-18T07:15:00Z",
                endAt = "2026-11-18T07:30:00Z",
                deltas = mapOf(
                    "gemini-5h" to 4.0,
                    "opencode-rolling" to 3.0,
                    "grok-weekly-credits" to 3.0
                )
            )
        )
        val board = ActivityAggregator.aggregate(
            snapshotWith(ActivitySummary(window5h = bins)),
            ActivityRange.H5
        )
        val peakDots = board.cells[0].let { it.agyDots + it.openCodeDots + it.grokDots + it.claudeDots }
        assertEquals(10, peakDots)

        val low = board.cells[1]
        assertEquals(10.0, low.totalDelta, 0.001)
        val lowDots = low.agyDots + low.openCodeDots + low.grokDots + low.claudeDots
        assertEquals("a bin at 10% of peak lights 1 dot, not one per provider", 1, lowDots)
        assertEquals(1, low.agyDots)
        assertEquals(0, low.openCodeDots)
        assertEquals(0, low.grokDots)

        board.cells.forEach { cell ->
            val dots = cell.agyDots + cell.openCodeDots + cell.grokDots + cell.claudeDots
            val expected = if (cell.totalDelta > 0.0) {
                ((cell.totalDelta / board.peakDelta) * 10.0).roundToInt().coerceIn(1, 10)
            } else {
                0
            }
            assertEquals("dots sum to the proportional total", expected, dots)
        }
    }

    @Test
    fun testMarkerOnlyBinHasIntensityZero() {
        val bin = ActivityBin(
            startAt = "2026-11-18T07:00:00Z",
            endAt = "2026-11-18T07:15:00Z",
            wallHits = listOf("gemini-5h"),
            resets = listOf("opencode-rolling")
        )
        val board = ActivityAggregator.aggregate(
            snapshotWith(ActivitySummary(window5h = listOf(bin))),
            ActivityRange.H5
        )
        val cell = board.cells.single()
        assertEquals(0, cell.intensityLevel)
        assertEquals(0, cell.agyDots + cell.openCodeDots + cell.grokDots + cell.claudeDots)
        assertTrue(cell.hasWallHit)
        assertTrue(cell.hasReset)
    }

    @Test
    fun testFutureBinsAreFlaggedAndExcludedFromDefaultSelection() {
        val bins = listOf(
            ActivityBin(
                startAt = "2026-11-18T11:45:00Z",
                endAt = "2026-11-18T12:00:00Z",
                deltas = mapOf("gemini-5h" to 5.0)
            ),
            ActivityBin(
                startAt = "2026-11-18T12:00:00Z",
                endAt = "2026-11-18T12:15:00Z",
                deltas = mapOf("gemini-5h" to 2.0)
            ),
            ActivityBin(
                startAt = "2026-11-18T12:15:00Z",
                endAt = "2026-11-18T12:30:00Z",
                deltas = mapOf("gemini-5h" to 99.0)
            ),
            ActivityBin(
                startAt = "not-a-timestamp",
                endAt = "also-invalid",
                deltas = mapOf("gemini-5h" to 1.0)
            )
        )
        val board = ActivityAggregator.aggregate(
            snapshotWith(ActivitySummary(window5h = bins)),
            ActivityRange.H5
        )
        assertEquals(
            listOf(false, false, true, false),
            board.cells.map { it.isFuture }
        )
        assertEquals("a future peak is not a default selection", 0, board.defaultSelectedIndex)
        assertEquals("a future bin never sets the scale", 5.0, board.peakDelta, 0.001)
        assertEquals(10, board.cells[0].agyDots)
    }

    @Test
    fun testAxisLabelsPerRange() {
        val snapshot = snapshotWith(
            ActivitySummary(
                window5h = listOf(
                    ActivityBin("2026-11-18T07:00:00Z", "2026-11-18T07:15:00Z")
                ),
                window24h = listOf(
                    ActivityBin("2026-11-18T13:00:00Z", "2026-11-18T14:00:00Z")
                ),
                window7d = listOf(
                    ActivityBin("2026-11-18T12:00:00Z", "2026-11-18T18:00:00Z")
                ),
                window30d = listOf(
                    ActivityBin("2026-11-16T00:00:00Z", "2026-11-17T00:00:00Z")
                )
            )
        )
        assertEquals(
            "07:00",
            ActivityAggregator.aggregate(snapshot, ActivityRange.H5, zone = java.time.ZoneOffset.UTC)
                .cells.single().axisLabel
        )
        assertEquals(
            "13:00",
            ActivityAggregator.aggregate(snapshot, ActivityRange.H24, zone = java.time.ZoneOffset.UTC)
                .cells.single().axisLabel
        )
        assertEquals(
            "Wed 18",
            ActivityAggregator.aggregate(snapshot, ActivityRange.D7, zone = java.time.ZoneOffset.UTC)
                .cells.single().axisLabel
        )
        assertEquals(
            "Nov 16",
            ActivityAggregator.aggregate(snapshot, ActivityRange.D30, zone = java.time.ZoneOffset.UTC)
                .cells.single().axisLabel
        )
    }

    @Test
    fun testCalloutFormatFlagsAndIdle() {
        val snapshot = snapshotWith(
            ActivitySummary(
                window24h = listOf(
                    ActivityBin(
                        startAt = "2026-11-18T22:12:00Z",
                        endAt = "2026-11-18T23:12:00Z",
                        deltas = mapOf("gemini-5h" to 17.0, "opencode-rolling" to 6.0),
                        wallHits = listOf("gemini-5h"),
                        resets = listOf("opencode-rolling")
                    ),
                    ActivityBin(
                        startAt = "2026-11-18T23:12:00Z",
                        endAt = "2026-11-18T23:22:00Z"
                    )
                )
            )
        )
        val board = ActivityAggregator.aggregate(
            snapshot,
            ActivityRange.H24,
            zone = java.time.ZoneOffset.UTC
        )
        assertEquals(
            "22:12–23:12 · 23 pts · AGY 17 · OpenCode 6 · 10% or less left · Reset",
            formatActivityCallout(board.cells[0], ActivityRange.H24, java.time.ZoneOffset.UTC)
        )
        assertEquals(
            "23:12–23:22 · No use",
            formatActivityCallout(board.cells[1], ActivityRange.H24, java.time.ZoneOffset.UTC)
        )
    }

    @Test
    fun testCalloutUsesSubOneValuesAndDayLabels() {
        val snapshot = snapshotWith(
            ActivitySummary(
                window5h = listOf(
                    ActivityBin(
                        startAt = "2026-11-18T07:00:00Z",
                        endAt = "2026-11-18T07:15:00Z",
                        deltas = mapOf("gemini-5h" to 0.4)
                    )
                ),
                window7d = listOf(
                    ActivityBin(
                        startAt = "2026-11-18T12:00:00Z",
                        endAt = "2026-11-18T18:00:00Z",
                        deltas = mapOf("gemini-5h" to 3.0)
                    )
                ),
                window30d = listOf(
                    ActivityBin(
                        startAt = "2026-11-16T00:00:00Z",
                        endAt = "2026-11-17T00:00:00Z",
                        deltas = mapOf("gemini-5h" to 8.0)
                    )
                )
            )
        )
        val zone = java.time.ZoneOffset.UTC
        val fiveHour = ActivityAggregator.aggregate(snapshot, ActivityRange.H5, zone = zone).cells.single()
        assertEquals(
            "07:00–07:15 · <1 pts · AGY <1",
            formatActivityCallout(fiveHour, ActivityRange.H5, zone)
        )
        val week = ActivityAggregator.aggregate(snapshot, ActivityRange.D7, zone = zone).cells.single()
        assertEquals(
            "Wed 12:00–18:00 · 3 pts · AGY 3",
            formatActivityCallout(week, ActivityRange.D7, zone)
        )
        val month = ActivityAggregator.aggregate(snapshot, ActivityRange.D30, zone = zone).cells.single()
        assertEquals(
            "Mon Nov 16 · 8 pts · AGY 8",
            formatActivityCallout(month, ActivityRange.D30, zone)
        )
    }

    private fun activityWithFirstBin(): ActivitySummary = ActivitySummary(
        window5h = listOf(
            ActivityBin(
                startAt = "2026-11-18T07:00:00Z",
                endAt = "2026-11-18T07:15:00Z",
                deltas = mapOf(
                    "gemini-5h" to 5.0,
                    "opencode-rolling" to 3.0,
                    "grok-weekly-credits" to 1.0
                ),
                wallHits = listOf("gemini-5h"),
                resets = listOf("gemini-5h")
            )
        ) + List(19) { index ->
            ActivityBin(
                startAt = "2026-11-18T07:${15 + index}:00Z",
                endAt = "2026-11-18T07:${16 + index}:00Z"
            )
        }
    )

    private fun snapshotWith(
        activity: ActivitySummary?,
        history: List<HistoryPoint> = emptyList()
    ): QuotaSnapshot = QuotaSnapshot(
        capturedAt = "2026-11-18T12:00:00Z",
        providers = listOf(
            ProviderQuota(
                id = "agy",
                displayName = "Antigravity (CLI)",
                subtitle = "Gemini 4 Argon, Gemini Pool & 3P",
                status = "ok",
                buckets = listOf(bucket("gemini-5h", "Gemini Pool 5h"))
            ),
            ProviderQuota(
                id = "opencode_go",
                displayName = "OpenCode Go",
                subtitle = "5h, Weekly & Monthly",
                status = "ok",
                buckets = listOf(bucket("opencode-rolling", "5-Hour Rolling"))
            ),
            ProviderQuota(
                id = "grok",
                displayName = "Grok",
                subtitle = "Build, Bot & Cursor Weekly",
                status = "ok",
                buckets = listOf(bucket("grok-weekly-credits", "Grok Weekly Credits"))
            )
        ),
        history = history,
        activity = activity
    )

    private fun bucket(id: String, label: String): QuotaBucket = QuotaBucket(
        id = id,
        group = "Test",
        label = label,
        windowType = "rolling",
        windowDurationHours = 5,
        remainingPercent = 50.0,
        usedPercent = 50.0
    )
}
