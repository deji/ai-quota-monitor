package com.aiquotamonitor.data.remote

import com.aiquotamonitor.data.repository.SyncSettings

/** Collector transport a candidate belongs to. */
enum class CollectorPath(val label: String) {
    TAILSCALE("Tailscale"),
    LAN("LAN")
}

/** One concrete collector attempt: endpoint, path, and how it authenticates. */
data class CollectorCandidate(
    val path: CollectorPath,
    val baseUrl: String,
    val auth: CollectorAuth
)

/**
 * Pure ordering of the configured collector endpoints.
 *
 * Only configured paths are returned, so an app with no LAN URL never probes one. The
 * last path that worked is attempted first, which keeps refreshes off a dead Tailscale
 * interface while at home; otherwise Tailscale is tried before the LAN. Both paths use
 * `settings.tailscaleToken` as the shared secret, but only the Tailscale path sends it
 * as a bearer token — the LAN path signs each request and verifies the collector's
 * `X-AQM-Response-Signature` response. A missing, invalid, or body-mismatched LAN
 * response signature raises `IOException`, so `QuotaRepositoryImpl` treats that LAN
 * attempt as unreachable and falls through to Tailscale or the Gist relay.
 */
object CollectorEndpointSelector {

    fun candidates(settings: SyncSettings, lastGood: CollectorPath? = null): List<CollectorCandidate> {
        val configured = ArrayList<CollectorCandidate>(2)
        if (settings.tailscaleUrl.isNotBlank()) {
            configured += CollectorCandidate(
                path = CollectorPath.TAILSCALE,
                baseUrl = settings.tailscaleUrl.trim(),
                auth = CollectorAuth.BEARER
            )
        }
        if (settings.lanUrl.isNotBlank()) {
            configured += CollectorCandidate(
                path = CollectorPath.LAN,
                baseUrl = settings.lanUrl.trim(),
                auth = CollectorAuth.SIGNED
            )
        }
        if (lastGood == null || configured.size < 2) return configured
        // Stable sort keeps TAILSCALE-before-LAN for the remaining candidate.
        return configured.sortedBy { if (it.path == lastGood) 0 else 1 }
    }
}
