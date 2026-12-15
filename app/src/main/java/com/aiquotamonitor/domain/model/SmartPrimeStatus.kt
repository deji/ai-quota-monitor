package com.aiquotamonitor.domain.model

import kotlinx.serialization.Serializable

@Serializable
data class SmartPrimeStatus(
    val policy: String = "active_hours_or_manual",
    val activeHoursStart: String = "08:00",
    val activeHoursEnd: String = "22:00",
    val grokTokenExpiresAt: String? = null,
    val grokTokenRemainingSeconds: Long? = null,
    val lastPrimedAt: String? = null,
    val primed: Boolean = false,
    val reason: String? = null,
    val signInRequired: Boolean = false
)

/**
 * Shared Grok OAuth lease label used by the dashboard strip and the wide widget.
 *
 * `SIGN IN` takes precedence whenever the collector reports that the Grok CLI is
 * signed out. Otherwise the existing lease semantics apply; callers choose what a
 * missing `grokTokenRemainingSeconds` means via [remainingIfNull] (the strip treats
 * it as `0L`, while the wide widget returns `null` instead of showing a fake label).
 */
internal fun SmartPrimeStatus.grokLeaseLabel(remainingIfNull: Long? = null): String? {
    if (signInRequired) return "SIGN IN"
    val remaining = grokTokenRemainingSeconds ?: remainingIfNull ?: return null
    return when {
        remaining <= 0L && primed -> "PRIMED"
        remaining <= 0L -> "EXPIRED"
        else -> "${(remaining / 60L).coerceAtLeast(1L)}m TTL"
    }
}
