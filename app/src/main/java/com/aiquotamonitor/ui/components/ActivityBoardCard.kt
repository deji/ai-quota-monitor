package com.aiquotamonitor.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.GridOn
import androidx.compose.material.icons.filled.Lightbulb
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.aiquotamonitor.domain.calculator.ActivityAggregator
import com.aiquotamonitor.domain.calculator.ActivityBoardModel
import com.aiquotamonitor.domain.calculator.ActivityCell
import com.aiquotamonitor.domain.calculator.formatActivityCallout
import com.aiquotamonitor.domain.calculator.formatPointValue
import com.aiquotamonitor.domain.model.ActivityRange
import com.aiquotamonitor.domain.model.ActivityViewMode
import com.aiquotamonitor.domain.model.QuotaPolarity
import com.aiquotamonitor.domain.model.QuotaSnapshot
import com.aiquotamonitor.domain.model.defaultViewMode
import com.aiquotamonitor.ui.theme.ProviderAgy
import com.aiquotamonitor.ui.theme.ProviderClaude
import com.aiquotamonitor.ui.theme.ProviderGrok
import com.aiquotamonitor.ui.theme.ProviderOpenCode
import com.aiquotamonitor.ui.theme.QuotaAmber
import com.aiquotamonitor.ui.theme.QuotaCoral
import com.aiquotamonitor.ui.theme.providerHue
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.ceil
import kotlin.math.min

/**
 * Activity Board: an LED column view for short horizons and a calendar Quilt
 * for multi-day horizons. Range changes follow [ActivityRange.defaultViewMode];
 * the LED/Quilt toggle overrides freely. Both views share the same callout,
 * markers and legend.
 */
@Composable
fun ActivityBoardCard(
    snapshot: QuotaSnapshot,
    polarity: QuotaPolarity,
    hiddenBucketIds: Set<String>,
    selectedBucketId: String?,
    selectedProviderId: String?,
    modifier: Modifier = Modifier
) {
    var rangeName by rememberSaveable { mutableStateOf(ActivityRange.H24.name) }
    var viewModeName by rememberSaveable { mutableStateOf(ActivityViewMode.LED_SPECTRUM.name) }
    var selectedIndex by remember { mutableStateOf<Int?>(null) }

    val range = ActivityRange.values().firstOrNull { it.name == rangeName } ?: ActivityRange.H24
    val viewMode = ActivityViewMode.values().firstOrNull { it.name == viewModeName }
        ?: ActivityViewMode.LED_SPECTRUM

    val effectiveBucketId = selectedBucketId?.takeIf { it !in hiddenBucketIds }
    val board = remember(snapshot, range, effectiveBucketId, selectedProviderId, hiddenBucketIds) {
        ActivityAggregator.aggregate(
            snapshot = snapshot,
            range = range,
            selectedBucketId = effectiveBucketId,
            hiddenBucketIds = hiddenBucketIds,
            selectedProviderId = selectedProviderId
        )
    }

    val activeIndex = selectedIndex
        ?.takeIf { it in board.cells.indices && !board.cells[it].isFuture }
        ?: board.defaultSelectedIndex
            .takeIf { it in board.cells.indices && !board.cells[it].isFuture }
    val selectedCell = activeIndex?.let { board.cells.getOrNull(it) }
    val scopedProviderId = normalizeProviderId(
        selectedProviderId ?: providerForBucket(snapshot, effectiveBucketId)
    )
    val scopeLabel = when {
        effectiveBucketId != null && selectedProviderId == null ->
            snapshot.findBucket(effectiveBucketId)?.shortHeaderLabel() ?: "Selected"
        selectedProviderId != null -> providerShortLabel(selectedProviderId)
        else -> "All Providers"
    }
    val visibleProviderIds = remember(snapshot, hiddenBucketIds) {
        snapshot.providers
            .filter { provider -> provider.buckets.any { it.id !in hiddenBucketIds } }
            .mapNotNull { normalizeProviderId(it.id) }
            .distinct()
    }
    val busiestUnit = when (range) {
        ActivityRange.H5 -> "15 minutes"
        ActivityRange.H24 -> "hour"
        ActivityRange.D7 -> "6 hours"
        ActivityRange.D30 -> "day"
    }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(26.dp))
            .background(MaterialTheme.colorScheme.surfaceContainer)
            .border(
                width = 1.dp,
                color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f),
                shape = RoundedCornerShape(26.dp)
            )
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "Activity · $scopeLabel",
                    style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onSurface,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                Text(
                    text = when (viewMode) {
                        ActivityViewMode.LED_SPECTRUM ->
                            "Taller = more used. Tallest = busiest $busiestUnit."
                        ActivityViewMode.GITHUB_QUILT ->
                            "Brighter = more used. Brightest = busiest $busiestUnit."
                    },
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    fontSize = 9.sp,
                    maxLines = 2
                )
            }

            Row(
                modifier = Modifier
                    .clip(RoundedCornerShape(12.dp))
                    .background(MaterialTheme.colorScheme.surfaceContainerHigh)
                    .padding(2.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp)
            ) {
                ViewModeToggle(
                    selected = viewMode == ActivityViewMode.LED_SPECTRUM,
                    label = "LED",
                    isLed = true,
                    onClick = { viewModeName = ActivityViewMode.LED_SPECTRUM.name }
                )
                ViewModeToggle(
                    selected = viewMode == ActivityViewMode.GITHUB_QUILT,
                    label = "Quilt",
                    isLed = false,
                    onClick = { viewModeName = ActivityViewMode.GITHUB_QUILT.name }
                )
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            ActivityRange.values().forEach { option ->
                val selected = option == range
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .height(30.dp)
                        .clip(RoundedCornerShape(10.dp))
                        .background(
                            if (selected) MaterialTheme.colorScheme.primaryContainer
                            else MaterialTheme.colorScheme.surfaceContainerHigh
                        )
                        .clickable {
                            rangeName = option.name
                            viewModeName = option.defaultViewMode().name
                            selectedIndex = null
                        },
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = option.label,
                        style = MaterialTheme.typography.labelSmall,
                        color = if (selected) MaterialTheme.colorScheme.onPrimaryContainer
                        else MaterialTheme.colorScheme.onSurfaceVariant,
                        fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
                        fontSize = 10.sp
                    )
                }
            }
        }

        CalloutBar(
            cell = selectedCell,
            range = range,
            hasData = board.hasData
        )

        if (!board.hasData) {
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(120.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(MaterialTheme.colorScheme.surfaceContainerHigh),
                contentAlignment = Alignment.Center
            ) {
                Text(
                    text = "No history yet.\nActivity appears after the collector records readings.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center
                )
            }
        } else {
            if (viewMode == ActivityViewMode.LED_SPECTRUM) {
                LedSpectrum(
                    board = board,
                    selectedProviderId = scopedProviderId,
                    selectedIndex = activeIndex,
                    onSelectIndex = { selectedIndex = it }
                )
            } else {
                ActivityQuilt(
                    board = board,
                    range = range,
                    selectedProviderId = scopedProviderId,
                    selectedIndex = activeIndex,
                    onSelectIndex = { selectedIndex = it }
                )
            }

            ActivityLegend(
                viewMode = viewMode,
                providerIds = if (scopedProviderId != null) listOf(scopedProviderId) else visibleProviderIds,
                selectedProviderId = scopedProviderId
            )

            ActivityFooter(board = board)
        }
    }
}

@Composable
private fun ViewModeToggle(
    selected: Boolean,
    label: String,
    isLed: Boolean,
    onClick: () -> Unit
) {
    Row(
        modifier = Modifier
            .height(32.dp)
            .clip(RoundedCornerShape(10.dp))
            .background(
                if (selected) MaterialTheme.colorScheme.primaryContainer
                else Color.Transparent
            )
            .clickable(onClick = onClick)
            .padding(horizontal = 7.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(3.dp)
    ) {
        Icon(
            imageVector = if (isLed) Icons.Default.Lightbulb else Icons.Default.GridOn,
            contentDescription = label,
            tint = if (selected) MaterialTheme.colorScheme.onPrimaryContainer
            else MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(13.dp)
        )
        Text(
            text = label,
            style = MaterialTheme.typography.labelSmall,
            color = if (selected) MaterialTheme.colorScheme.onPrimaryContainer
            else MaterialTheme.colorScheme.onSurfaceVariant,
            fontWeight = FontWeight.Bold,
            fontSize = 9.sp
        )
    }
}

@Composable
private fun CalloutBar(
    cell: ActivityCell?,
    range: ActivityRange,
    hasData: Boolean
) {
    val text = when {
        !hasData -> "No history yet — activity appears after the first recorded readings."
        cell == null -> "Tap a column or quilt cell to inspect that interval."
        else -> formatActivityCallout(cell, range)
    }
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(MaterialTheme.colorScheme.surfaceContainerHigh)
            .padding(horizontal = 10.dp, vertical = 8.dp)
    ) {
        Text(
            text = text,
            style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
            color = MaterialTheme.colorScheme.onSurface,
            fontSize = 10.sp,
            maxLines = 2,
            softWrap = true
        )
    }
}

@Composable
private fun LedSpectrum(
    board: ActivityBoardModel,
    selectedProviderId: String?,
    selectedIndex: Int?,
    onSelectIndex: (Int) -> Unit
) {
    val visibleCells = remember(board.cells) {
        // Never cap the columns: the tallest one must be the busiest bin.
        board.cells.filterNot { it.isFuture }
    }
    val unlit = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.14f)
    val highlight = MaterialTheme.colorScheme.primary
    val currentOnSelect by rememberUpdatedState(onSelectIndex)
    val textMeasurer = rememberTextMeasurer()
    val labelStyle = TextStyle(
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        fontSize = 9.sp
    )
    val summary = remember(visibleCells) {
        val peak = visibleCells.maxOfOrNull { it.totalDelta } ?: 0.0
        val wallHits = visibleCells.count { it.hasWallHit }
        val resets = visibleCells.count { it.hasReset }
        buildString {
            append("Activity LED chart, ${visibleCells.size} intervals. ")
            append("Busiest ${formatPointValue(peak)} points.")
            if (wallHits > 0) append(" $wallHits near limit.")
            if (resets > 0) append(" $resets reset${if (resets == 1) "" else "s"}.")
        }
    }

    Column(modifier = Modifier.fillMaxWidth()) {
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(132.dp)
                .pointerInput(visibleCells) {
                    detectTapGestures { tap ->
                        if (visibleCells.isEmpty()) return@detectTapGestures
                        val columnWidth = size.width.toFloat() / visibleCells.size
                        val local = (tap.x / columnWidth).toInt()
                            .coerceIn(0, visibleCells.lastIndex)
                        currentOnSelect(visibleCells[local].index)
                    }
                }
        ) {
            Canvas(
                modifier = Modifier
                    .fillMaxSize()
                    .semantics { contentDescription = summary }
            ) {
                if (visibleCells.isEmpty()) return@Canvas
                val columnWidth = size.width / visibleCells.size
                val laneHeight = 2.dp.toPx()
                val laneGap = 2.dp.toPx()
                val topGap = 2.dp.toPx()
                val markerArea = topGap + laneHeight * 2 + laneGap * 2
                val usageHeight = (size.height - markerArea).coerceAtLeast(1f)
                val rowHeight = usageHeight / DOT_ROWS
                val dotRadius = min(columnWidth * 0.30f, rowHeight * 0.31f)
                val coralLaneTop = usageHeight + topGap
                val amberLaneTop = coralLaneTop + laneHeight + laneGap
                val markerWidth = columnWidth * 0.60f

                visibleCells.forEachIndexed { localIndex, cell ->
                    val centerX = columnWidth * (localIndex + 0.5f)
                    repeat(DOT_ROWS) { row ->
                        drawCircle(
                            color = unlit,
                            radius = dotRadius,
                            center = Offset(
                                centerX,
                                usageHeight - rowHeight * (row + 0.5f)
                            )
                        )
                    }

                    val stacks = if (selectedProviderId == null) {
                        listOf(
                            cell.agyDots to ProviderAgy,
                            cell.openCodeDots to ProviderOpenCode,
                            cell.grokDots to ProviderGrok,
                            cell.claudeDots to ProviderClaude
                        )
                    } else {
                        listOf(
                            dotsForProvider(cell, selectedProviderId) to
                                providerHue(selectedProviderId)
                        )
                    }
                    var startRow = 0
                    stacks.forEach { (count, color) ->
                        drawProviderStack(
                            centerX = centerX,
                            usageHeight = usageHeight,
                            rowHeight = rowHeight,
                            dotRadius = dotRadius,
                            startRow = startRow,
                            count = count,
                            color = color
                        )
                        startRow += count
                    }

                    val markerLeft = centerX - markerWidth / 2f
                    if (cell.hasWallHit) {
                        drawRect(
                            color = QuotaCoral,
                            topLeft = Offset(markerLeft, coralLaneTop),
                            size = Size(markerWidth, laneHeight)
                        )
                    }
                    if (cell.hasReset) {
                        drawRect(
                            color = QuotaAmber,
                            topLeft = Offset(markerLeft, amberLaneTop),
                            size = Size(markerWidth, laneHeight)
                        )
                    }

                    if (selectedIndex == cell.index) {
                        drawRoundRect(
                            color = highlight,
                            topLeft = Offset(centerX - columnWidth * 0.42f, 0f),
                            size = Size(columnWidth * 0.84f, size.height),
                            cornerRadius = CornerRadius(3.dp.toPx()),
                            style = Stroke(width = 1.4.dp.toPx())
                        )
                    }
                }
            }
        }

        Canvas(
            modifier = Modifier
                .fillMaxWidth()
                .height(14.dp)
        ) {
            if (visibleCells.isEmpty()) return@Canvas
            val columnWidth = size.width / visibleCells.size
            val gap = 6.dp.toPx()
            val layouts = visibleCells.map { textMeasurer.measure(it.axisLabel, labelStyle) }
            val maxLabelWidth = layouts.maxOf { it.size.width }.toFloat()
            val step = ceil((maxLabelWidth + gap) / columnWidth).toInt().coerceAtLeast(1)
            var previousRight = Float.NEGATIVE_INFINITY
            (minOf(step / 2, visibleCells.lastIndex) until visibleCells.size step step).forEach { idx ->
                val layout = layouts[idx]
                val centerX = columnWidth * (idx + 0.5f)
                val x = (centerX - layout.size.width / 2f)
                    .coerceIn(0f, (size.width - layout.size.width).coerceAtLeast(0f))
                if (x >= previousRight + gap) {
                    drawText(layout, topLeft = Offset(x, 0f))
                    previousRight = x + layout.size.width
                }
            }
        }
    }
}

private fun dotsForProvider(cell: ActivityCell, providerId: String): Int = when (providerId.lowercase()) {
    "agy" -> cell.agyDots
    "opencode", "opencode_go" -> cell.openCodeDots
    "grok" -> cell.grokDots
    "claude" -> cell.claudeDots
    else -> cell.agyDots + cell.openCodeDots + cell.grokDots + cell.claudeDots
}

private fun DrawScope.drawProviderStack(
    centerX: Float,
    usageHeight: Float,
    rowHeight: Float,
    dotRadius: Float,
    startRow: Int,
    count: Int,
    color: Color
) {
    repeat(count.coerceAtLeast(0)) { index ->
        val row = startRow + index
        if (row >= DOT_ROWS) return@repeat
        drawCircle(
            color = color.copy(alpha = 0.95f),
            radius = dotRadius,
            center = Offset(centerX, usageHeight - rowHeight * (row + 0.5f))
        )
    }
}

@Composable
private fun ActivityQuilt(
    board: ActivityBoardModel,
    range: ActivityRange,
    selectedProviderId: String?,
    selectedIndex: Int?,
    onSelectIndex: (Int) -> Unit
) {
    val baseRows: Int
    val columns: Int
    val baseHeight: Dp
    when (range) {
        ActivityRange.H5 -> {
            baseRows = 5
            columns = 4
            baseHeight = 148.dp
        }
        ActivityRange.H24 -> {
            baseRows = 4
            columns = 6
            baseHeight = 148.dp
        }
        ActivityRange.D7 -> {
            baseRows = 7
            columns = 4
            baseHeight = 178.dp
        }
        ActivityRange.D30 -> {
            baseRows = 5
            columns = 7
            baseHeight = 168.dp
        }
    }
    val rows = maxOf(baseRows, (board.cells.size + columns - 1) / columns)
    val gridHeight = baseHeight * (rows.toFloat() / baseRows)
    val rowLabels = remember(board.cells, columns, rows) {
        List(rows) { row -> board.cells.getOrNull(row * columns)?.axisLabel.orEmpty() }
    }
    val columnLabels = remember(range, board.cells) {
        when (range) {
            ActivityRange.H5 -> listOf("+0m", "+15m", "+30m", "+45m")
            ActivityRange.H24 -> listOf("+0h", "+1h", "+2h", "+3h", "+4h", "+5h")
            ActivityRange.D7 -> List(4) { column ->
                val label = board.cells.getOrNull(column)?.let(::localStartTimeLabel).orEmpty()
                if (startsNextDay(board.cells, column)) "$label +1d" else label
            }
            ActivityRange.D30 -> listOf("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        }
    }

    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(3.dp)
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .height(12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(3.dp)
        ) {
            Spacer(modifier = Modifier.width(ROW_LABEL_WIDTH))
            columnLabels.forEach { label ->
                Box(
                    modifier = Modifier.weight(1f),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = label,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        fontSize = 9.sp,
                        maxLines = 1,
                        softWrap = false
                    )
                }
            }
        }

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .height(gridHeight),
            verticalArrangement = Arrangement.spacedBy(3.dp)
        ) {
            repeat(rows) { row ->
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .weight(1f),
                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        text = rowLabels.getOrElse(row) { "" },
                        modifier = Modifier.width(ROW_LABEL_WIDTH),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        fontSize = 9.sp,
                        maxLines = 1,
                        softWrap = false
                    )
                    repeat(columns) { column ->
                        val cellIndex = row * columns + column
                        val cell = board.cells.getOrNull(cellIndex)
                        QuiltCell(
                            cell = cell,
                            range = range,
                            selectedProviderId = selectedProviderId,
                            isSelected = selectedIndex == cellIndex &&
                                cell != null && !cell.isFuture,
                            onClick = { onSelectIndex(cellIndex) },
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxHeight()
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun QuiltCell(
    cell: ActivityCell?,
    range: ActivityRange,
    selectedProviderId: String?,
    isSelected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier
) {
    val isFuture = cell?.isFuture == true
    val level = cell?.intensityLevel ?: 0
    val fill = if (isFuture) Color.Transparent else quiltLevelColor(level, selectedProviderId)
    val interactive = cell != null && !isFuture
    val description = when {
        cell == null -> "Empty"
        isFuture -> "Future"
        else -> formatActivityCallout(cell, range)
    }
    val shape = RoundedCornerShape(4.dp)

    Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(1.dp)) {
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f)
                .then(
                    if (isSelected) {
                        Modifier.border(
                            width = 1.5.dp,
                            color = MaterialTheme.colorScheme.primary,
                            shape = RoundedCornerShape(6.dp)
                        )
                    } else {
                        Modifier
                    }
                )
                .padding(2.dp)
                .clip(shape)
                .background(fill)
                .then(if (interactive) Modifier.clickable(onClick = onClick) else Modifier)
                .semantics { contentDescription = description }
        )
        QuiltMarkers(
            hasWallHit = cell?.hasWallHit == true && !isFuture,
            hasReset = cell?.hasReset == true && !isFuture
        )
    }
}

@Composable
private fun QuiltMarkers(
    hasWallHit: Boolean,
    hasReset: Boolean
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .height(5.dp),
        verticalArrangement = Arrangement.spacedBy(1.dp)
    ) {
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(2.dp)
                .clip(RoundedCornerShape(1.dp))
                .background(if (hasWallHit) QuotaCoral else Color.Transparent)
        )
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(2.dp)
                .clip(RoundedCornerShape(1.dp))
                .background(if (hasReset) QuotaAmber else Color.Transparent)
        )
    }
}

@Composable
private fun quiltLevelColor(level: Int, providerId: String?): Color {
    if (level <= 0) return MaterialTheme.colorScheme.surfaceContainerHigh
    val base = if (providerId != null) providerHue(providerId) else MaterialTheme.colorScheme.onSurface
    val alpha = when (level) {
        1 -> 0.20f
        2 -> 0.40f
        3 -> 0.65f
        else -> 0.95f
    }
    return base.copy(alpha = alpha)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ActivityLegend(
    viewMode: ActivityViewMode,
    providerIds: List<String>,
    selectedProviderId: String?
) {
    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp)
    ) {
        if (viewMode == ActivityViewMode.LED_SPECTRUM) {
            providerIds.forEach { providerId ->
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    Box(
                        modifier = Modifier
                            .size(8.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(providerHue(providerId))
                    )
                    LegendText(providerShortLabel(providerId))
                }
            }
        } else {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp)
            ) {
                LegendText("Less")
                (0..4).forEach { level ->
                    Box(
                        modifier = Modifier
                            .size(10.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(quiltLevelColor(level, selectedProviderId))
                    )
                }
                LegendText("More", modifier = Modifier.padding(start = 2.dp))
            }
        }

        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            Box(
                modifier = Modifier
                    .width(10.dp)
                    .height(3.dp)
                    .clip(RoundedCornerShape(1.dp))
                    .background(QuotaCoral)
            )
            LegendText("10% or less left")
        }
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            Box(
                modifier = Modifier
                    .width(10.dp)
                    .height(3.dp)
                    .clip(RoundedCornerShape(1.dp))
                    .background(QuotaAmber)
            )
            LegendText("Limit reset")
        }
        LegendText("Points = % of each limit used, added up. Not tokens.")
    }
}

@Composable
private fun LegendText(
    text: String,
    modifier: Modifier = Modifier
) {
    Text(
        text = text,
        modifier = modifier,
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        fontSize = 9.sp
    )
}

@Composable
private fun ActivityFooter(board: ActivityBoardModel) {
    val counts = buildList {
        if (board.wallHitCount > 0) add("${board.wallHitCount} near limit")
        if (board.resetCount > 0) {
            add("${board.resetCount} reset${if (board.resetCount == 1) "" else "s"}")
        }
    }
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Text(
            text = if (board.peakDelta > 0.0) {
                "Busiest: ${formatPointValue(board.peakDelta)} pts"
            } else {
                "No use"
            },
            style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            fontSize = 9.sp,
            maxLines = 1
        )
        if (counts.isNotEmpty()) {
            Text(
                text = counts.joinToString(" · "),
                style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                fontSize = 9.sp,
                maxLines = 1
            )
        }
    }
}

private fun localStartTimeLabel(cell: ActivityCell): String {
    val instant = parseInstantOrNull(cell.startAt) ?: return cell.shortLabel
    return HHMM_FORMAT.format(instant.atZone(ZoneId.systemDefault()))
}

/** True when a 7d column falls on the day after its row label. */
private fun startsNextDay(cells: List<ActivityCell>, column: Int): Boolean {
    val zone = ZoneId.systemDefault()
    val rowDay = cells.firstOrNull()?.let { parseInstantOrNull(it.startAt) }?.atZone(zone)?.toLocalDate()
    val day = cells.getOrNull(column)?.let { parseInstantOrNull(it.startAt) }?.atZone(zone)?.toLocalDate()
    return rowDay != null && day != null && day.isAfter(rowDay)
}

private val HHMM_FORMAT = DateTimeFormatter.ofPattern("HH:mm", Locale.US)
private val ROW_LABEL_WIDTH = 38.dp
private const val DOT_ROWS = 10
