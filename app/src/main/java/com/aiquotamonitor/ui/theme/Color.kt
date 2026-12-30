package com.aiquotamonitor.ui.theme

import androidx.compose.ui.graphics.Color

// Semantic Quota Status Colors
val QuotaEmerald = Color(0xFF5CE196) // Healthy / Plentiful
val QuotaEmeraldDark = Color(0xFF00522B)
val QuotaEmeraldContainer = Color(0xFF00391C)

val QuotaAmber = Color(0xFFFFB951) // Warning / Fast Burn / Target Pace
val QuotaAmberDark = Color(0xFF452B00)
val QuotaAmberContainer = Color(0xFF301D00)

val QuotaCoral = Color(0xFFFFB4AB) // Critical / Bottleneck
val QuotaCoralDark = Color(0xFF690005)
val QuotaCoralContainer = Color(0xFF410002)

val QuotaCyan = Color(0xFF80D4DC) // Primed / Ready / Active
val QuotaCyanDark = Color(0xFF004F58)
val QuotaCyanContainer = Color(0xFF00363D)

// Provider identity colours: the single source of truth for every surface
// (Chronograph, Selected Pool Strip, Activity Board, previews, and widgets).
val ProviderAgy = Color(0xFF38BDF8)
val ProviderOpenCode = Color(0xFFA78BFA)
val ProviderGrok = Color(0xFF5CE196)
val ProviderClaude = Color(0xFFF472B6)
val ProviderUnknown = Color(0xFF94A3B8)

fun providerHue(providerId: String?): Color = when (providerId?.lowercase()) {
    "agy" -> ProviderAgy
    "opencode", "opencode_go" -> ProviderOpenCode
    "grok" -> ProviderGrok
    "claude" -> ProviderClaude
    else -> ProviderUnknown
}

// Dark Palette Foundation (Avant-Garde & Modern M3 Expressive)
val SurfaceDark = Color(0xFF0B0F12)
val SurfaceContainerLowest = Color(0xFF080C0E)
val SurfaceContainerLow = Color(0xFF11161A)
val SurfaceContainer = Color(0xFF171D22)
val SurfaceContainerHigh = Color(0xFF1E252B)
val SurfaceContainerHighest = Color(0xFF262E35)

val OutlineDark = Color(0xFF3E484F)
val OutlineVariantDark = Color(0xFF2A3238)

val TextPrimaryDark = Color(0xFFE2E8F0)
val TextSecondaryDark = Color(0xFF94A3B8)
val TextTertiaryDark = Color(0xFF64748B)

// Accent Glows
val GlowOrange = Color(0xFFFF7A00)
val GlowCyan = Color(0xFF22D3EE)
val GlowGreen = Color(0xFF10B981)
