package com.aiquotamonitor.data.repository

import android.content.Context
import com.aiquotamonitor.data.local.PreferencesStore
import com.aiquotamonitor.data.local.SeedData
import com.aiquotamonitor.data.remote.CollectorEndpointSelector
import com.aiquotamonitor.data.remote.CollectorPath
import com.aiquotamonitor.data.remote.GistRelayClient
import com.aiquotamonitor.data.remote.TailscaleApiClient
import com.aiquotamonitor.domain.model.MAX_WIDE_WIDGET_SLOTS
import com.aiquotamonitor.domain.model.QuotaSnapshot
import com.aiquotamonitor.domain.model.SmartPrimeStatus
import com.aiquotamonitor.widget.WidgetUpdater
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json

class QuotaRepositoryImpl(
    private val preferencesStore: PreferencesStore,
    private val tailscaleClient: TailscaleApiClient = TailscaleApiClient(),
    private val gistClient: GistRelayClient = GistRelayClient(),
    private val json: Json = Json { ignoreUnknownKeys = true },
    private val context: Context? = null,
    private val clock: () -> Long = { System.currentTimeMillis() }
) : QuotaRepository {

    private val settingsMutex = Mutex()

    /**
     * Serializes every network/snapshot writer (manual refresh, background auto-sync,
     * connection probes, Grok priming, and active-hours updates) so responses can never
     * be applied out of order. Auto-sync ticks skip immediately instead of queueing.
     */
    private val syncMutex = Mutex()

    /** Monotonic sequence used as defense-in-depth against stale response application. */
    private var syncGeneration = 0L

    private var baseSnapshot: QuotaSnapshot
    private val _snapshotFlow: MutableStateFlow<QuotaSnapshot>
    override val snapshotFlow: StateFlow<QuotaSnapshot>

    private val _connectionStateFlow = MutableStateFlow(ConnectionState.DEMO_SEED)
    override val connectionStateFlow: StateFlow<ConnectionState> = _connectionStateFlow.asStateFlow()

    private val _syncErrorFlow = MutableStateFlow<String?>(null)
    override val syncErrorFlow: StateFlow<String?> = _syncErrorFlow.asStateFlow()

    override val settingsFlow: StateFlow<SyncSettings> = preferencesStore.settingsFlow
    override val hiddenBucketIdsFlow: StateFlow<Set<String>> = preferencesStore.hiddenBucketIdsFlow
    override val pinnedBucketIdFlow: StateFlow<String?> = preferencesStore.pinnedBucketIdFlow
    override val compactWidgetBucketIdFlow: StateFlow<String?> = preferencesStore.compactWidgetBucketIdFlow
    override val wideWidgetBucketIdsFlow: StateFlow<List<String>> = preferencesStore.wideWidgetBucketIdsFlow

    private val _isAutoSyncingFlow = MutableStateFlow(false)
    override val isAutoSyncingFlow: StateFlow<Boolean> = _isAutoSyncingFlow.asStateFlow()

    private val _lastSyncAttemptEpochMsFlow = MutableStateFlow(0L)
    override val lastSyncAttemptEpochMsFlow: StateFlow<Long> = _lastSyncAttemptEpochMsFlow.asStateFlow()

    init {
        // Attempt to load cached snapshot from preferences or fallback to rich SeedData
        val cachedSnapshot = loadValidCachedSnapshot()
        val initialSnapshot = if (cachedSnapshot != null) {
            _connectionStateFlow.value = ConnectionState.OFFLINE
            cachedSnapshot
        } else {
            SeedData.createSeedSnapshot()
        }

        baseSnapshot = initialSnapshot
        _snapshotFlow = MutableStateFlow(initialSnapshot)
        snapshotFlow = _snapshotFlow.asStateFlow()
    }

    override suspend fun refresh(forceTailscale: Boolean, isManual: Boolean): Result<QuotaSnapshot> =
        refreshInternal(forceTailscale = forceTailscale, isManual = isManual, notifyWidgets = true)

    /**
     * Background refresh entry point used by `WidgetSyncWorker`. Shares [syncMutex] and
     * [syncGeneration] with the foreground activity while suppressing the unmanaged
     * fire-and-forget widget broadcast so the worker awaits `WidgetUpdater.updateAllWidgets`
     * deterministically before `doWork()` returns.
     */
    suspend fun refreshForWidget(): Result<QuotaSnapshot> =
        refreshInternal(forceTailscale = false, isManual = false, notifyWidgets = false)

    private suspend fun refreshInternal(
        forceTailscale: Boolean,
        isManual: Boolean,
        notifyWidgets: Boolean
    ): Result<QuotaSnapshot> = withContext(Dispatchers.IO) {
        // Background ticks skip immediately rather than queueing behind an in-flight
        // manual operation (or another auto-sync tick). `tryLock` makes the skip
        // decision and the acquisition a single atomic operation, so a manual refresh
        // cannot slip in between the check and the lock.
        if (!isManual) {
            if (!syncMutex.tryLock()) {
                return@withContext Result.success(_snapshotFlow.value)
            }
        } else {
            syncMutex.lock()
        }
        try {
            val generation = ++syncGeneration
            _lastSyncAttemptEpochMsFlow.value = clock()
            if (isManual) {
                _connectionStateFlow.value = ConnectionState.SYNCING
            } else {
                // Background auto-sync must never disable settings buttons or corrupt
                // testConnection's prior-state restoration; use the dedicated flag.
                _isAutoSyncingFlow.value = true
            }
            try {
                performRefreshLocked(forceTailscale, isManual, generation, notifyWidgets)
            } finally {
                if (!isManual) {
                    _isAutoSyncingFlow.value = false
                }
            }
        } finally {
            syncMutex.unlock()
        }
    }

    private suspend fun performRefreshLocked(
        forceTailscale: Boolean,
        isManual: Boolean,
        generation: Long,
        notifyWidgets: Boolean = true
    ): Result<QuotaSnapshot> {
        val settings = settingsFlow.value
        val collectorFailures = mutableListOf<String>()
        var gistError: String? = null

        // 1. Primary Paths: collector endpoints, last-good path first.
        for (candidate in collectorCandidates(settings)) {
            try {
                val liveSnapshot = if (isManual) {
                    tailscaleClient.triggerRefresh(
                        baseUrl = candidate.baseUrl,
                        token = settings.tailscaleToken.ifBlank { null },
                        auth = candidate.auth
                    )
                } else {
                    tailscaleClient.fetchQuota(
                        baseUrl = candidate.baseUrl,
                        token = settings.tailscaleToken.ifBlank { null },
                        auth = candidate.auth
                    )
                }
                recordCollectorPath(candidate.path)
                _syncErrorFlow.value = null
                applyNewSnapshot(
                    liveSnapshot,
                    connectionStateFor(candidate.path),
                    generation,
                    notifyWidgets
                )
                return Result.success(liveSnapshot)
            } catch (e: Exception) {
                collectorFailures += "${candidate.path.label} unreachable (${e.message ?: "Connection failed"})"
                // Fall through to the next collector path, then Cloud Relay.
            }
        }

        if (forceTailscale && collectorFailures.isNotEmpty()) {
            // `forceTailscale` means "collector only, never fall back to the Gist relay".
            _connectionStateFlow.value = ConnectionState.OFFLINE
            val reason = "Collector refresh failed: ${collectorFailures.joinToString("; ")}"
            _syncErrorFlow.value = reason
            return Result.failure(IOException(reason))
        }

        // 2. Fallback Path: Encrypted Cloud Relay (Secret GitHub Gist)
        if (settings.gistId.isNotBlank() && settings.gistAesKey.isNotBlank()) {
            try {
                val relaySnapshot = gistClient.fetchAndDecryptSnapshot(
                    gistId = settings.gistId,
                    aesKey = settings.gistAesKey,
                    githubToken = settings.githubToken.ifBlank { null }
                )
                _syncErrorFlow.value = null
                applyNewSnapshot(relaySnapshot, ConnectionState.CLOUD_RELAY_SYNCED, generation, notifyWidgets)
                return Result.success(relaySnapshot)
            } catch (e: Exception) {
                gistError = e.message ?: "Decryption or network error"
                // Fall through to cached / seed snapshot
            }
        }

        // 3. Fallback: Local Cache or Demo Seed Data
        val errorParts = buildList {
            addAll(collectorFailures)
            gistError?.let { add("Cloud relay failed ($it)") }
        }
        val failureReason = if (errorParts.isNotEmpty()) {
            errorParts.joinToString("; ")
        } else if (!settings.hasUsableTransport) {
            "No sync endpoints configured"
        } else {
            "Sync endpoints unreachable"
        }

        val cached = loadValidCachedSnapshot()
        if (cached != null) {
            _syncErrorFlow.value = "$failureReason. Using cached snapshot."
            applyNewSnapshot(cached, ConnectionState.OFFLINE, generation, notifyWidgets)
            return Result.success(cached)
        }

        val seed = SeedData.createSeedSnapshot()
        _syncErrorFlow.value = "$failureReason. Showing demo simulation data."
        applyNewSnapshot(seed, ConnectionState.DEMO_SEED, generation, notifyWidgets)
        return Result.success(seed)
    }

    override suspend fun primeGrok(): Result<SmartPrimeStatus> = withContext(Dispatchers.IO) {
        syncMutex.withLock {
            val generation = ++syncGeneration
            val settings = settingsFlow.value
            val candidates = collectorCandidates(settings)
            if (candidates.isEmpty()) {
                // In demo / offline mode, simulate prime and clearly indicate offline demo status
                val current = _snapshotFlow.value
                val simulatedPrime = current.smartPrime.copy(
                    grokTokenRemainingSeconds = 5400L, // 90 minutes
                    lastPrimedAt = java.time.Instant.now().toString(),
                    primed = true,
                    reason = "offline_demo_primed"
                )
                val updatedSnapshot = current.copy(smartPrime = simulatedPrime)
                applyNewSnapshot(updatedSnapshot, _connectionStateFlow.value, generation)
                _syncErrorFlow.value = "Offline simulation: Grok primed locally (no collector endpoint configured)"
                return@withLock Result.success(simulatedPrime)
            }

            _lastSyncAttemptEpochMsFlow.value = clock()
            val failures = mutableListOf<String>()
            for (candidate in candidates) {
                try {
                    val freshSnapshot = tailscaleClient.primeGrok(
                        baseUrl = candidate.baseUrl,
                        token = settings.tailscaleToken.ifBlank { null },
                        auth = candidate.auth
                    )
                    recordCollectorPath(candidate.path)
                    _syncErrorFlow.value = null
                    applyNewSnapshot(freshSnapshot, connectionStateFor(candidate.path), generation)
                    if (!freshSnapshot.smartPrime.primed) {
                        _syncErrorFlow.value = if (freshSnapshot.smartPrime.signInRequired) {
                            "Grok CLI signed out — run grok login on the collector Mac"
                        } else {
                            "Grok token not primed: ${freshSnapshot.smartPrime.reason}"
                        }
                    }
                    return@withLock Result.success(freshSnapshot.smartPrime)
                } catch (e: Exception) {
                    failures += "${candidate.path.label} unreachable (${e.message ?: "Connection failed"})"
                }
            }
            Result.failure(IOException("Grok prime failed: ${failures.joinToString("; ")}"))
        }
    }

    override suspend fun updateActiveHours(start: String, end: String): Result<QuotaSnapshot> = withContext(Dispatchers.IO) {
        val updated = settingsMutex.withLock {
            val current = preferencesStore.settingsFlow.value
            val merged = current.copy(activeHoursStart = start, activeHoursEnd = end)
            preferencesStore.saveSettings(merged)
            merged
        }

        val candidates = collectorCandidates(updated)
        if (candidates.isNotEmpty()) {
            syncMutex.withLock {
                val generation = ++syncGeneration
                _lastSyncAttemptEpochMsFlow.value = clock()
                val failures = mutableListOf<String>()
                for (candidate in candidates) {
                    try {
                        val snapshot = tailscaleClient.updateActiveHours(
                            baseUrl = candidate.baseUrl,
                            token = updated.tailscaleToken.ifBlank { null },
                            start = start,
                            end = end,
                            auth = candidate.auth
                        )
                        recordCollectorPath(candidate.path)
                        _syncErrorFlow.value = null
                        applyNewSnapshot(snapshot, connectionStateFor(candidate.path), generation)
                        return@withLock Result.success(snapshot)
                    } catch (e: Exception) {
                        failures += "${candidate.path.label} unreachable (${e.message ?: "Connection failed"})"
                    }
                }
                Result.failure(IOException("Active hours sync failed: ${failures.joinToString("; ")}"))
            }
        } else {
            Result.success(_snapshotFlow.value)
        }
    }

    override suspend fun saveSettings(settings: SyncSettings): Result<QuotaSnapshot> = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            val latest = preferencesStore.settingsFlow.value
            val merged = latest.copy(
                tailscaleUrl = settings.tailscaleUrl,
                lanUrl = settings.lanUrl,
                tailscaleToken = settings.tailscaleToken,
                gistId = settings.gistId,
                gistAesKey = settings.gistAesKey,
                githubToken = settings.githubToken
            )
            preferencesStore.saveSettings(merged)
        }
        _lastSyncAttemptEpochMsFlow.value = clock()
        refresh(forceTailscale = false, isManual = true)
    }

    override suspend fun testConnection(overrideSettings: SyncSettings?): Result<QuotaSnapshot> = withContext(Dispatchers.IO) {
        val candidate = if (overrideSettings != null) {
            val latest = preferencesStore.settingsFlow.value
            latest.copy(
                tailscaleUrl = overrideSettings.tailscaleUrl,
                lanUrl = overrideSettings.lanUrl,
                tailscaleToken = overrideSettings.tailscaleToken,
                gistId = overrideSettings.gistId,
                gistAesKey = overrideSettings.gistAesKey,
                githubToken = overrideSettings.githubToken
            )
        } else {
            preferencesStore.settingsFlow.value
        }

        if (!candidate.hasUsableTransport) {
            val error = "No sync endpoints configured to test"
            _syncErrorFlow.value = error
            return@withContext Result.failure(IllegalStateException(error))
        }

        var persistMergedSettings = false
        val result = syncMutex.withLock {
            val generation = ++syncGeneration
            _lastSyncAttemptEpochMsFlow.value = clock()
            val priorState = _connectionStateFlow.value
            _connectionStateFlow.value = ConnectionState.SYNCING
            val restoreState = if (priorState != ConnectionState.SYNCING) {
                priorState
            } else {
                if (loadValidCachedSnapshot() != null) ConnectionState.OFFLINE else ConnectionState.DEMO_SEED
            }
            val collectorFailures = mutableListOf<String>()

            for (collector in collectorCandidates(candidate)) {
                try {
                    val liveSnapshot = tailscaleClient.triggerRefresh(
                        baseUrl = collector.baseUrl,
                        token = candidate.tailscaleToken.ifBlank { null },
                        auth = collector.auth
                    )
                    recordCollectorPath(collector.path)
                    persistMergedSettings = overrideSettings != null
                    _syncErrorFlow.value = null
                    applyNewSnapshot(liveSnapshot, connectionStateFor(collector.path), generation)
                    return@withLock Result.success(liveSnapshot)
                } catch (e: Exception) {
                    collectorFailures += "${collector.path.label} unreachable (${e.message ?: "Connection failed"})"
                }
            }

            if (candidate.gistId.isNotBlank() && candidate.gistAesKey.isNotBlank()) {
                try {
                    val relaySnapshot = gistClient.fetchAndDecryptSnapshot(
                        gistId = candidate.gistId,
                        aesKey = candidate.gistAesKey,
                        githubToken = candidate.githubToken.ifBlank { null }
                    )
                    persistMergedSettings = overrideSettings != null
                    _syncErrorFlow.value = null
                    applyNewSnapshot(relaySnapshot, ConnectionState.CLOUD_RELAY_SYNCED, generation)
                    return@withLock Result.success(relaySnapshot)
                } catch (e: Exception) {
                    val gistError = e.message ?: "Decryption or network error"
                    val errorParts = buildList {
                        addAll(collectorFailures)
                        add("Cloud relay failed ($gistError)")
                    }
                    _syncErrorFlow.value = errorParts.joinToString("; ")
                    if (generation == syncGeneration) {
                        _connectionStateFlow.value = restoreState
                    }
                    return@withLock Result.failure(Exception(_syncErrorFlow.value))
                }
            }

            val errorMsg = collectorFailures.joinToString("; ").ifBlank {
                "No collector endpoint configured to test"
            }
            _syncErrorFlow.value = errorMsg
            if (generation == syncGeneration) {
                _connectionStateFlow.value = restoreState
            }
            Result.failure(IOException(errorMsg))
        }

        // Persist a successful draft probe only after releasing `syncMutex`, keeping
        // `settingsMutex` strictly disjoint from `syncMutex` (never nested) so the
        // lock order cannot invert and deadlock Save/Test against a refresh.
        if (persistMergedSettings) {
            settingsMutex.withLock {
                val latest = preferencesStore.settingsFlow.value
                preferencesStore.saveSettings(
                    latest.copy(
                        tailscaleUrl = candidate.tailscaleUrl,
                        lanUrl = candidate.lanUrl,
                        tailscaleToken = candidate.tailscaleToken,
                        gistId = candidate.gistId,
                        gistAesKey = candidate.gistAesKey,
                        githubToken = candidate.githubToken
                    )
                )
            }
        }

        result
    }

    override suspend fun updateSettings(settings: SyncSettings) = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            val latest = preferencesStore.settingsFlow.value
            val merged = latest.copy(
                tailscaleUrl = settings.tailscaleUrl,
                lanUrl = settings.lanUrl,
                tailscaleToken = settings.tailscaleToken,
                gistId = settings.gistId,
                gistAesKey = settings.gistAesKey,
                githubToken = settings.githubToken
            )
            preferencesStore.saveSettings(merged)
        }
    }

    override suspend fun setHiddenBuckets(hiddenIds: Set<String>) = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            preferencesStore.saveHiddenBucketIds(hiddenIds)
            val pinned = preferencesStore.getPinnedBucketId()
            if (pinned != null && hiddenIds.contains(pinned)) {
                preferencesStore.savePinnedBucketId(null)
            }
        }
        triggerWidgetUpdates()
    }

    override suspend fun toggleBucketVisibility(bucketId: String) = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            val current = preferencesStore.getHiddenBucketIds()
            val updated = if (current.contains(bucketId)) {
                current - bucketId
            } else {
                current + bucketId
            }
            preferencesStore.saveHiddenBucketIds(updated)
            if (updated.contains(bucketId) && preferencesStore.getPinnedBucketId() == bucketId) {
                preferencesStore.savePinnedBucketId(null)
            }
        }
        triggerWidgetUpdates()
    }

    override suspend fun setPinnedBucket(bucketId: String?) = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            if (bucketId != null) {
                val currentHidden = preferencesStore.getHiddenBucketIds()
                if (currentHidden.contains(bucketId)) {
                    preferencesStore.saveHiddenBucketIds(currentHidden - bucketId)
                }
            }
            preferencesStore.savePinnedBucketId(bucketId)
        }
        triggerWidgetUpdates()
    }

    override suspend fun setCompactWidgetBucket(bucketId: String?) = withContext(Dispatchers.IO) {
        val sanitized = bucketId?.trim()?.takeIf { it.isNotEmpty() }
        settingsMutex.withLock {
            preferencesStore.saveCompactWidgetBucketId(sanitized)
            if (sanitized != null) {
                unhideConcreteBucketIds(listOf(sanitized))
            }
        }
        triggerWidgetUpdates()
    }

    override suspend fun setWideWidgetBuckets(bucketIds: List<String>) = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            preferencesStore.saveWideWidgetBucketIds(bucketIds)
            unhideConcreteBucketIds(preferencesStore.getWideWidgetBucketIds())
        }
        triggerWidgetUpdates()
    }

    override suspend fun toggleWideWidgetBucket(bucketId: String) = withContext(Dispatchers.IO) {
        settingsMutex.withLock {
            val trimmed = bucketId.trim()
            if (trimmed.isNotEmpty()) {
                val current = preferencesStore.getWideWidgetBucketIds()
                val next = when {
                    current.contains(trimmed) -> current - trimmed
                    current.size < MAX_WIDE_WIDGET_SLOTS -> (current + trimmed).distinct()
                    else -> (current.take(MAX_WIDE_WIDGET_SLOTS - 1) + trimmed).distinct()
                }
                preferencesStore.saveWideWidgetBucketIds(next)
                unhideConcreteBucketIds(listOf(trimmed))
            }
        }
        triggerWidgetUpdates()
    }

    /**
     * Remove concrete bucket ids from the hidden set in the current [settingsMutex]
     * transaction. `role:` tokens are never bucket ids and must not touch visibility.
     */
    private fun unhideConcreteBucketIds(ids: Collection<String>) {
        val concreteIds = ids
            .filter { it.isNotBlank() && !it.startsWith("role:", ignoreCase = true) }
            .toSet()
        if (concreteIds.isEmpty()) return
        val currentHidden = preferencesStore.getHiddenBucketIds()
        val stillHidden = currentHidden - concreteIds
        if (stillHidden != currentHidden) {
            preferencesStore.saveHiddenBucketIds(stillHidden)
        }
    }

    override fun setSnapshotForSimulation(simulated: QuotaSnapshot) {
        _snapshotFlow.value = simulated
    }

    override fun resetSimulation() {
        _snapshotFlow.value = baseSnapshot
    }

    private fun loadValidCachedSnapshot(): QuotaSnapshot? {
        val cached = preferencesStore.getCachedSnapshotJson()
        if (cached.isNullOrBlank()) return null
        return try {
            json.decodeFromString<QuotaSnapshot>(cached)
        } catch (_: Exception) {
            null
        }
    }

    /**
     * Configured collector candidates in attempt order. Reads the persisted last-good path
     * without taking `settingsMutex`, so callers already holding `syncMutex` never nest it.
     */
    private fun collectorCandidates(settings: SyncSettings) = CollectorEndpointSelector.candidates(
        settings = settings,
        lastGood = preferencesStore.getLastGoodCollectorPath()
    )

    private fun recordCollectorPath(path: CollectorPath) {
        preferencesStore.saveLastGoodCollectorPath(path)
    }

    private fun connectionStateFor(path: CollectorPath): ConnectionState = when (path) {
        CollectorPath.TAILSCALE -> ConnectionState.TAILSCALE_LIVE
        CollectorPath.LAN -> ConnectionState.LAN_LIVE
    }

    private fun applyNewSnapshot(
        snapshot: QuotaSnapshot,
        state: ConnectionState,
        generation: Long? = null,
        notifyWidgets: Boolean = true
    ) {
        // Never let an older in-flight response overwrite a newer committed snapshot.
        if (generation != null && generation != syncGeneration) return
        baseSnapshot = snapshot
        _snapshotFlow.value = snapshot
        _connectionStateFlow.value = state
        if (state == ConnectionState.TAILSCALE_LIVE ||
            state == ConnectionState.LAN_LIVE ||
            state == ConnectionState.CLOUD_RELAY_SYNCED
        ) {
            try {
                preferencesStore.saveCachedSnapshotJson(json.encodeToString(snapshot))
            } catch (_: Exception) {}
        }

        if (notifyWidgets) {
            triggerWidgetUpdates()
        }
    }

    private fun triggerWidgetUpdates() {
        context?.let { ctx ->
            try {
                kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
                    WidgetUpdater.updateAllWidgets(ctx)
                }
            } catch (_: Exception) {}
        }
    }
}

/**
 * Process-scoped holder ensuring `MainActivity` and `WidgetSyncWorker` share the same
 * `PreferencesStore` and `QuotaRepositoryImpl` instance (and therefore the same
 * `syncMutex`, `settingsMutex`, and monotonic `syncGeneration` counter).
 */
object QuotaRepositoryProvider {
    @Volatile
    private var preferencesStore: PreferencesStore? = null

    @Volatile
    private var repository: QuotaRepositoryImpl? = null

    fun getPreferencesStore(context: Context): PreferencesStore {
        val appContext = context.applicationContext
        return preferencesStore ?: synchronized(this) {
            preferencesStore ?: PreferencesStore(appContext).also { preferencesStore = it }
        }
    }

    fun getRepository(context: Context): QuotaRepositoryImpl {
        val appContext = context.applicationContext
        return repository ?: synchronized(this) {
            repository ?: QuotaRepositoryImpl(
                preferencesStore = getPreferencesStore(appContext),
                context = appContext
            ).also { repository = it }
        }
    }
}
