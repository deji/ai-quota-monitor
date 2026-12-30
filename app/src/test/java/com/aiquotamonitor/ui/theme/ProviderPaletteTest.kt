package com.aiquotamonitor.ui.theme

import androidx.compose.ui.graphics.Color
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.cbrt
import kotlin.math.pow
import kotlin.math.sqrt

class ProviderPaletteTest {

    private fun srgbToLinear(channel: Float): Double {
        val c = channel.toDouble()
        return if (c <= 0.04045) c / 12.92 else ((c + 0.055) / 1.055).pow(2.4)
    }

    private fun oklab(color: Color): DoubleArray {
        val r = srgbToLinear(color.red)
        val g = srgbToLinear(color.green)
        val b = srgbToLinear(color.blue)
        val l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
        val m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
        val s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
        val lRoot = cbrt(l)
        val mRoot = cbrt(m)
        val sRoot = cbrt(s)
        return doubleArrayOf(
            0.2104542553 * lRoot + 0.7936177850 * mRoot - 0.0040720468 * sRoot,
            1.9779984951 * lRoot - 2.4285922050 * mRoot + 0.4505937099 * sRoot,
            0.0259040371 * lRoot + 0.7827717662 * mRoot - 0.8086757660 * sRoot
        )
    }

    private fun oklabDistance(first: Color, second: Color): Double {
        val a = oklab(first)
        val b = oklab(second)
        val dl = a[0] - b[0]
        val da = a[1] - b[1]
        val db = a[2] - b[2]
        return 100.0 * sqrt(dl * dl + da * da + db * db)
    }

    @Test
    fun testProviderHuesAreWellSeparatedInOklab() {
        val providers = listOf(
            "AGY" to ProviderAgy,
            "OpenCode" to ProviderOpenCode,
            "Grok" to ProviderGrok,
            "Claude" to ProviderClaude,
            "Unknown" to ProviderUnknown
        )
        for (i in providers.indices) {
            for (j in i + 1 until providers.size) {
                val (first, firstColor) = providers[i]
                val (second, secondColor) = providers[j]
                val distance = oklabDistance(firstColor, secondColor)
                assertTrue(
                    "$first vs $second OKLab distance $distance must be at least 10",
                    distance >= 10.0
                )
            }
        }
    }

    @Test
    fun testProviderHuesStayClearOfAmberAndWallCoral() {
        val providers = listOf(
            "AGY" to ProviderAgy,
            "OpenCode" to ProviderOpenCode,
            "Claude" to ProviderClaude,
            "Unknown" to ProviderUnknown
        )
        providers.forEach { (name, color) ->
            val amberDistance = oklabDistance(color, QuotaAmber)
            val coralDistance = oklabDistance(color, QuotaCoral)
            assertTrue("$name vs amber OKLab distance $amberDistance must be at least 10", amberDistance >= 10.0)
            assertTrue("$name vs wall coral OKLab distance $coralDistance must be at least 10", coralDistance >= 10.0)
        }
    }

    @Test
    fun testGrokMatchesHealthyEmeraldAndStaysOutOfStatusCheck() {
        assertEquals(QuotaEmerald, ProviderGrok)
        assertEquals(Color(0xFF5CE196), ProviderGrok)
    }

    @Test
    fun testAgyMovedOffTheOldSkyBlue() {
        assertNotEquals(Color(0xFF38BDF8), ProviderAgy)
        assertTrue(
            "AGY must stay distinct from Claude's sky blue",
            oklabDistance(ProviderAgy, ProviderClaude) >= 10.0
        )
    }

    @Test
    fun testProviderHueIsCaseInsensitiveAndAcceptsOpenCodeAliases() {
        assertEquals(ProviderAgy, providerHue("agy"))
        assertEquals(ProviderAgy, providerHue("AGY"))
        assertEquals(ProviderOpenCode, providerHue("opencode"))
        assertEquals(ProviderOpenCode, providerHue("opencode_go"))
        assertEquals(ProviderOpenCode, providerHue("OpenCode_Go"))
        assertEquals(ProviderGrok, providerHue("Grok"))
        assertEquals(ProviderClaude, providerHue("CLAUDE"))
        assertEquals(ProviderUnknown, providerHue(null))
        assertEquals(ProviderUnknown, providerHue("something-else"))
    }
}
