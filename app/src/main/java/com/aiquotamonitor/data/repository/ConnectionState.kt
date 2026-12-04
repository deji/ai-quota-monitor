package com.aiquotamonitor.data.repository

enum class ConnectionState(val label: String, val isStale: Boolean = false) {
    TAILSCALE_LIVE("Tailscale Live"),
    LAN_LIVE("Home LAN"),
    CLOUD_RELAY_SYNCED("Cloud Relay"),
    DEMO_SEED("Demo Mode"),
    SYNCING("Refreshing..."),
    OFFLINE("Offline Cache"),
    STALE("Stale Snapshot", isStale = true)
}

data class SyncSettings(
    val tailscaleUrl: String = "",
    val lanUrl: String = "",
    val tailscaleToken: String = "",
    val gistId: String = "",
    val gistAesKey: String = "",
    val githubToken: String = "",
    val activeHoursStart: String = "08:00",
    val activeHoursEnd: String = "22:00"
) {
    val hasUsableTransport: Boolean
        get() = tailscaleUrl.isNotBlank() ||
            lanUrl.isNotBlank() ||
            (gistId.isNotBlank() && gistAesKey.isNotBlank())

    /** True when at least one collector endpoint (Tailscale or home LAN) is configured. */
    val hasCollectorTransport: Boolean
        get() = tailscaleUrl.isNotBlank() || lanUrl.isNotBlank()
}
