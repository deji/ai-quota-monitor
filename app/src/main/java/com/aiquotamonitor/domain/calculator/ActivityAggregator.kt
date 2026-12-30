package com.aiquotamonitor.domain.calculator

import com.aiquotamonitor.domain.model.ActivityBin
import com.aiquotamonitor.domain.model.ActivityRange
import com.aiquotamonitor.domain.model.ActivitySummary
import com.aiquotamonitor.domain.model.QuotaSnapshot
import java.time.Instant
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.roundToInt

/** One normalized column or quilt cell in the activity board. */
data class ActivityCell(
    val index: Int,
    val startAt: String,
    val endAt: String,
    val shortLabel: String,
    val tooltipDateLabel: String,
    val totalDelta: Double,
    val agyDelta: Double,
    val openCodeDelta: Double,
    val grokDelta: Double,
    val claudeDelta: Double,
    val intensityLevel: Int,
    val agyDots: Int,
    val openCodeDots: Int,
    val grokDots: Int,
    val claudeDots: Int,
    val hasWallHit: Boolean,
    val hasReset: Boolean,
    val dominantProviderId: String?,
    val isFuture: Boolean = false,
    val axisLabel: String = ""
)

/** Pure, deterministic view model for the Activity Board's LED and Quilt views. */
data class ActivityBoardModel(
    val range: ActivityRange,
    val cells: List<ActivityCell> = emptyList(),
    val activeCount: Int = 0,
    val peakDelta: Double = 0.0,
    val resetCount: Int = 0,
    val wallHitCount: Int = 0,
    val defaultSelectedIndex: Int = 0,
    val hasData: Boolean = false,
    val selectedBucketId: String? = null,
    val selectedProviderId: String? = null
)

/**
 * Aggregates collector activity bins into a provider-aware activity board.
 *
 * Filtering precedence is a concrete bucket (tapped Chronograph wedge), then a
 * provider legend selection, then every visible bucket ("All"). Hidden buckets
 * are always excluded. When the snapshot predates activity support, bins are
 * synthesized honestly from [QuotaSnapshot.history] instead of inventing data.
 */
object ActivityAggregator {

    fun aggregate(
        snapshot: QuotaSnapshot,
        range: ActivityRange,
        selectedBucketId: String? = null,
        hiddenBucketIds: Set<String> = emptySet(),
        selectedProviderId: String? = null,
        zone: ZoneId = ZoneId.systemDefault()
    ): ActivityBoardModel {
        val bucketProvider = bucketProviderMap(snapshot)
        val cleanProvider = selectedProviderId?.let(::normalizeProviderId)
        val cleanBucket = selectedBucketId?.takeIf { it !in hiddenBucketIds }

        val relevantBucketIds: Set<String> = when {
            cleanBucket != null -> setOf(cleanBucket)
            cleanProvider != null -> bucketProvider
                .filterValues { it == cleanProvider }
                .keys
                .filterNot { it in hiddenBucketIds }
                .toSet()
            else -> bucketProvider.keys.filterNot { it in hiddenBucketIds }.toSet()
        }

        val bins = snapshot.activity?.window(range)?.takeIf { it.isNotEmpty() }
            ?: synthesizeFromHistory(snapshot, relevantBucketIds)

        if (bins.isEmpty()) {
            return ActivityBoardModel(
                range = range,
                cells = emptyList(),
                defaultSelectedIndex = 0,
                hasData = false,
                selectedBucketId = cleanBucket,
                selectedProviderId = cleanProvider
            )
        }

        val capturedAt = parseInstant(snapshot.capturedAt)
        val rawCells = bins.mapIndexed { index, bin ->
            buildCell(
                index = index,
                bin = bin,
                range = range,
                relevantBucketIds = relevantBucketIds,
                bucketProvider = bucketProvider,
                zone = zone,
                capturedAt = capturedAt
            )
        }

        val peakDelta = rawCells.filterNot { it.isFuture }.maxOfOrNull { it.totalDelta } ?: 0.0
        val cells = rawCells.map { cell -> quantize(cell, peakDelta) }

        val nonFutureCells = cells.filterNot { it.isFuture }
        val activeCount = nonFutureCells.count { it.totalDelta > 0.0 || it.hasReset || it.hasWallHit }
        val resetCount = nonFutureCells.count { it.hasReset }
        val wallHitCount = nonFutureCells.count { it.hasWallHit }
        val defaultIndex = nonFutureCells
            .filter { it.totalDelta > 0.0 }
            .maxByOrNull { it.totalDelta }
            ?.index
            ?: nonFutureCells.lastOrNull { it.totalDelta > 0.0 || it.hasReset || it.hasWallHit }?.index
            ?: nonFutureCells.lastOrNull()?.index
            ?: cells.firstOrNull()?.index
            ?: 0

        return ActivityBoardModel(
            range = range,
            cells = cells,
            activeCount = activeCount,
            peakDelta = peakDelta,
            resetCount = resetCount,
            wallHitCount = wallHitCount,
            defaultSelectedIndex = defaultIndex,
            hasData = nonFutureCells.any { it.totalDelta > 0.0 || it.hasReset || it.hasWallHit },
            selectedBucketId = cleanBucket,
            selectedProviderId = cleanProvider
        )
    }

    private fun buildCell(
        index: Int,
        bin: ActivityBin,
        range: ActivityRange,
        relevantBucketIds: Set<String>,
        bucketProvider: Map<String, String>,
        zone: ZoneId,
        capturedAt: Instant?
    ): ActivityCell {
        var agyDelta = 0.0
        var openCodeDelta = 0.0
        var grokDelta = 0.0
        var claudeDelta = 0.0

        bin.deltas.forEach { (bucketId, delta) ->
            if (bucketId !in relevantBucketIds || delta <= 0.0) return@forEach
            when (bucketProvider[bucketId]) {
                "agy" -> agyDelta += delta
                "opencode" -> openCodeDelta += delta
                "grok" -> grokDelta += delta
                "claude" -> claudeDelta += delta
            }
        }

        // Sum the rounded parts, so a bin with use always has a provider to colour.
        val totalDelta = listOf(agyDelta, openCodeDelta, grokDelta, claudeDelta).sumOf(::roundToTenth)
        val hasWallHit = bin.wallHits.any { it in relevantBucketIds }
        val hasReset = bin.resets.any { it in relevantBucketIds }

        val labels = labelsFor(bin, range, zone)
        val startInstant = parseInstant(bin.startAt)
        val isFuture = startInstant != null && capturedAt != null && startInstant.isAfter(capturedAt)

        return ActivityCell(
            index = index,
            startAt = bin.startAt,
            endAt = bin.endAt,
            shortLabel = labels.shortLabel,
            tooltipDateLabel = labels.tooltipDateLabel,
            totalDelta = roundToTenth(totalDelta),
            agyDelta = roundToTenth(agyDelta),
            openCodeDelta = roundToTenth(openCodeDelta),
            grokDelta = roundToTenth(grokDelta),
            claudeDelta = roundToTenth(claudeDelta),
            intensityLevel = 0,
            agyDots = 0,
            openCodeDots = 0,
            grokDots = 0,
            claudeDots = 0,
            hasWallHit = hasWallHit,
            hasReset = hasReset,
            dominantProviderId = dominantProvider(agyDelta, openCodeDelta, grokDelta, claudeDelta),
            isFuture = isFuture,
            axisLabel = labels.axisLabel
        )
    }

    private fun quantize(cell: ActivityCell, peakDelta: Double): ActivityCell {
        if (cell.totalDelta <= 0.0) {
            return cell.copy(intensityLevel = 0)
        }
        val level = if (peakDelta <= 0.0) {
            1
        } else {
            ((cell.totalDelta / peakDelta) * 4.0).roundToInt().coerceIn(1, 4)
        }
        val dots = providerDots(
            agy = cell.agyDelta,
            openCode = cell.openCodeDelta,
            grok = cell.grokDelta,
            claude = cell.claudeDelta,
            peak = peakDelta
        )
        return cell.copy(
            intensityLevel = level,
            agyDots = dots[0],
            openCodeDots = dots[1],
            grokDots = dots[2],
            claudeDots = dots[3]
        )
    }

    /**
     * Column height is proportional to total use: total dots =
     * round(total / peak * 10), clamped to 1..10 when total > 0. The dots are
     * split between providers by largest remainder so they always add up to
     * the total and a tiny provider may legitimately get zero dots.
     */
    private fun providerDots(agy: Double, openCode: Double, grok: Double, claude: Double, peak: Double): IntArray {
        val values = doubleArrayOf(agy, openCode, grok, claude)
        val total = values.sum()
        if (total <= 0.0) return intArrayOf(0, 0, 0, 0)
        val totalDots = if (peak <= 0.0) {
            1
        } else {
            ((total / peak) * MAX_LED_DOTS).roundToInt().coerceIn(1, MAX_LED_DOTS)
        }
        val exact = DoubleArray(values.size) { values[it] / total * totalDots }
        val dots = IntArray(values.size) { exact[it].toInt() }
        val remaining = totalDots - dots.sum()
        val order = values.indices.sortedWith(
            compareByDescending<Int> { exact[it] - dots[it] }.thenBy { it }
        )
        repeat(remaining) { slot ->
            dots[order[slot % order.size]] += 1
        }
        return dots
    }

    private fun dominantProvider(agy: Double, openCode: Double, grok: Double, claude: Double): String? {
        val ranked = listOf(
            "agy" to agy,
            "opencode" to openCode,
            "grok" to grok,
            "claude" to claude
        ).filter { it.second > 0.0 }
        if (ranked.isEmpty()) return null
        return ranked.maxByOrNull { it.second }?.first
    }

    private fun synthesizeFromHistory(
        snapshot: QuotaSnapshot,
        relevantBucketIds: Set<String>
    ): List<ActivityBin> {
        val points = snapshot.history
        if (points.size < 2) return emptyList()
        return points.zipWithNext().map { (previous, current) ->
            val deltas = mutableMapOf<String, Double>()
            val wallHits = mutableListOf<String>()
            val resets = mutableListOf<String>()

            relevantBucketIds.forEach { bucketId ->
                val before = previous.bucketRemaining[bucketId]
                val after = current.bucketRemaining[bucketId]
                if (before != null && after != null) {
                    val delta = before - after
                    if (delta > 0.0) deltas[bucketId] = delta
                    if (after <= 10.0) wallHits.add(bucketId)
                    if (after - before >= 10.0) resets.add(bucketId)
                }
            }

            ActivityBin(
                startAt = previous.capturedAt,
                endAt = current.capturedAt,
                deltas = deltas,
                wallHits = wallHits.sorted(),
                resets = resets.sorted()
            )
        }
    }

    private fun bucketProviderMap(snapshot: QuotaSnapshot): Map<String, String> {
        val map = mutableMapOf<String, String>()
        snapshot.providers.forEach { provider ->
            val normalized = normalizeProviderId(provider.id)
            provider.buckets.forEach { bucket -> map[bucket.id] = normalized }
        }
        return map
    }

    private fun normalizeProviderId(providerId: String): String = when (providerId.lowercase()) {
        "opencode_go", "opencode" -> "opencode"
        else -> providerId.lowercase()
    }

    private fun ActivitySummary.window(range: ActivityRange): List<ActivityBin> = when (range) {
        ActivityRange.H5 -> window5h
        ActivityRange.H24 -> window24h
        ActivityRange.D7 -> window7d
        ActivityRange.D30 -> window30d
    }

    private data class CellLabels(
        val shortLabel: String,
        val tooltipDateLabel: String,
        val axisLabel: String
    )

    private fun labelsFor(bin: ActivityBin, range: ActivityRange, zone: ZoneId): CellLabels {
        val start = parseInstant(bin.startAt)
        val end = parseInstant(bin.endAt)
        if (start == null) {
            return CellLabels(bin.startAt, bin.startAt, bin.startAt)
        }
        val startZoned = start.atZone(zone)
        return when (range) {
            ActivityRange.H5, ActivityRange.H24 -> {
                val short = TIME_FORMAT.format(startZoned)
                val endLabel = end?.let { TIME_FORMAT.format(it.atZone(zone)) } ?: short
                CellLabels(
                    shortLabel = short,
                    tooltipDateLabel = "$short–$endLabel · ${DAY_FORMAT.format(startZoned)}",
                    axisLabel = short
                )
            }
            ActivityRange.D7 -> {
                val period = PERIOD_LABELS[(startZoned.hour / 6).coerceIn(0, PERIOD_LABELS.lastIndex)]
                CellLabels(
                    shortLabel = period,
                    tooltipDateLabel = "${DAY_OF_WEEK_FORMAT.format(startZoned)} · $period",
                    axisLabel = DAY_SHORT_DATE_FORMAT.format(startZoned)
                )
            }
            ActivityRange.D30 -> {
                // window30d bins are Monday 00:00 UTC..Sunday 24:00 UTC calendar days,
                // so format labels in UTC to keep 5x7 weekday columns and dates aligned.
                val startUtc = start.atZone(ZoneOffset.UTC)
                val short = MONTH_DAY_FORMAT.format(startUtc)
                CellLabels(
                    shortLabel = short,
                    tooltipDateLabel = DAY_DATE_FORMAT.format(startUtc),
                    axisLabel = short
                )
            }
        }
    }

    private fun parseInstant(iso: String): Instant? = try {
        Instant.parse(iso)
    } catch (_: Exception) {
        null
    }

    private fun roundToTenth(value: Double): Double = (value * 10.0).roundToInt() / 10.0

    private const val MAX_LED_DOTS = 10
    private val PERIOD_LABELS = listOf("Night", "AM", "PM", "Eve")
    private val TIME_FORMAT = DateTimeFormatter.ofPattern("HH:mm", Locale.US)
    private val DAY_FORMAT = DateTimeFormatter.ofPattern("EEE MMM d", Locale.US)
    private val DAY_OF_WEEK_FORMAT = DateTimeFormatter.ofPattern("EEE", Locale.US)
    private val DAY_SHORT_DATE_FORMAT = DateTimeFormatter.ofPattern("EEE d", Locale.US)
    private val MONTH_DAY_FORMAT = DateTimeFormatter.ofPattern("MMM d", Locale.US)
    private val DAY_DATE_FORMAT = DateTimeFormatter.ofPattern("EEE MMM d", Locale.US)
}

/** Rounds to whole points, but a positive value below one point reads "<1". */
internal fun formatPointValue(value: Double): String {
    if (value <= 0.0) return "0"
    val rounded = value.roundToInt()
    return if (rounded == 0) "<1" else rounded.toString()
}

/**
 * Shared callout text for the LED and Quilt views:
 * `22:12–23:12 · 23 pts · AGY 17 · OpenCode 6`, plus ` · 10% or less left`
 * and/or ` · Reset` when flagged. Idle bins read `<label> · No use`.
 */
internal fun formatActivityCallout(
    cell: ActivityCell,
    range: ActivityRange,
    zone: ZoneId = ZoneId.systemDefault()
): String {
    val label = activityCalloutLabel(cell, range, zone)
    val parts = mutableListOf(label)
    if (cell.totalDelta > 0.0) {
        parts += "${formatPointValue(cell.totalDelta)} pts"
        if (cell.agyDelta > 0.0) parts += "AGY ${formatPointValue(cell.agyDelta)}"
        if (cell.openCodeDelta > 0.0) parts += "OpenCode ${formatPointValue(cell.openCodeDelta)}"
        if (cell.grokDelta > 0.0) parts += "Grok ${formatPointValue(cell.grokDelta)}"
        if (cell.claudeDelta > 0.0) parts += "Claude ${formatPointValue(cell.claudeDelta)}"
    } else {
        parts += "No use"
    }
    if (cell.hasWallHit) parts += "10% or less left"
    if (cell.hasReset) parts += "Reset"
    return parts.joinToString(" · ")
}

internal fun activityCalloutLabel(
    cell: ActivityCell,
    range: ActivityRange,
    zone: ZoneId = ZoneId.systemDefault()
): String = when (range) {
    ActivityRange.H5, ActivityRange.H24 -> localTimeRangeLabel(cell, zone) ?: cell.shortLabel
    ActivityRange.D7 -> {
        val start = parseInstantOrNull(cell.startAt)
        val timeRange = localTimeRangeLabel(cell, zone)
        if (start == null || timeRange == null) {
            cell.tooltipDateLabel
        } else {
            "${CALLOUT_DAY_OF_WEEK_FORMAT.format(start.atZone(zone))} $timeRange"
        }
    }
    ActivityRange.D30 -> cell.tooltipDateLabel
}

private fun localTimeRangeLabel(cell: ActivityCell, zone: ZoneId): String? {
    val start = parseInstantOrNull(cell.startAt) ?: return null
    val startLabel = CALLOUT_TIME_FORMAT.format(start.atZone(zone))
    val end = parseInstantOrNull(cell.endAt) ?: return startLabel
    return "$startLabel–${CALLOUT_TIME_FORMAT.format(end.atZone(zone))}"
}

private val CALLOUT_TIME_FORMAT = DateTimeFormatter.ofPattern("HH:mm", Locale.US)
private val CALLOUT_DAY_OF_WEEK_FORMAT = DateTimeFormatter.ofPattern("EEE", Locale.US)

private fun parseInstantOrNull(iso: String): Instant? = try {
    Instant.parse(iso)
} catch (_: Exception) {
    null
}
