package com.aiquotamonitor.data.remote

import com.aiquotamonitor.domain.model.QuotaSnapshot
import java.io.IOException
import java.net.InetAddress
import java.net.URI
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.Json
import okhttp3.Dns
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

/** How a collector request proves it is allowed to read quota data. */
enum class CollectorAuth {
    /** `Authorization: Bearer <token>` — used over the Tailscale tunnel only. */
    BEARER,

    /** `X-AQM-Signature` only — used over the cleartext home LAN, never sends the token. */
    SIGNED
}

/**
 * PLACEHOLDER timeouts: short enough that an unreachable Tailscale address falls back to
 * the LAN path quickly, and measured values should replace these once the app runs against
 * the real collector on the home Wi-Fi and Tailscale.
 */
object CollectorTimeouts {
    const val CONNECT_TIMEOUT_SECONDS: Long = 2L
    const val READ_TIMEOUT_SECONDS: Long = 10L
    const val WRITE_TIMEOUT_SECONDS: Long = 10L
}

/**
 * Resolves names for the LAN client but refuses any address outside the private ranges,
 * so a `*.local` (or any) hostname can never resolve to a public Internet address and
 * receive a signed request.
 */
class PrivateAddressDns(private val delegate: Dns = Dns.SYSTEM) : Dns {

    override fun lookup(hostname: String): List<InetAddress> {
        val addresses = delegate.lookup(hostname)
        if (addresses.isEmpty()) {
            throw UnknownHostException("No address for $hostname")
        }
        for (address in addresses) {
            if (!isPrivateAddress(address)) {
                throw UnknownHostException(
                    "Refusing non-private address for LAN collector host $hostname"
                )
            }
        }
        return addresses
    }

    private fun isPrivateAddress(address: InetAddress): Boolean =
        address.isSiteLocalAddress || address.isLinkLocalAddress || address.isLoopbackAddress
}

/** Suffixes that only make sense on a home network: mDNS or the router's own DNS. */
private val LOCAL_COLLECTOR_SUFFIXES = listOf(".local", ".home.arpa", ".home", ".lan")

/**
 * True for a router-DNS or mDNS name such as `mac-mini.local`,
 * `mac-mini.home.arpa`, `collector.home`, or `collector.lan`. The suffix must be
 * the final label(s) and at least one non-empty label must precede it, so
 * `evil.homeexample.com` and a bare `.lan` are not local names.
 */
internal fun isLocalCollectorName(host: String): Boolean {
    // A trailing root dot (`mac-mini.local.`) is the same name; strip it so it
    // cannot skip the private-only DNS guard.
    val lowerHost = host.trimEnd('.').lowercase()
    return LOCAL_COLLECTOR_SUFFIXES.any { suffix ->
        lowerHost.endsWith(suffix) && lowerHost.length > suffix.length
    }
}

/**
 * Keeps Tailscale/MagicDNS resolution intact while forcing every local name
 * (`.local`, `.home.arpa`, `.home`, `.lan`) through [PrivateAddressDns].
 *
 * Applied to both the bearer and signed clients so a local name typed into the
 * Tailscale URL field cannot resolve to a public address either.
 */
class LocalNameGuardedDns(
    private val delegate: Dns = Dns.SYSTEM,
    private val privateDns: Dns = PrivateAddressDns(delegate)
) : Dns {

    override fun lookup(hostname: String): List<InetAddress> =
        if (isLocalCollectorName(hostname)) privateDns.lookup(hostname) else delegate.lookup(hostname)
}

open class TailscaleApiClient(
    private val bearerClient: OkHttpClient = defaultBearerClient(),
    private val lanClient: OkHttpClient = defaultLanClient(),
    private val json: Json = Json { ignoreUnknownKeys = true },
    private val clockMillis: () -> Long = { System.currentTimeMillis() },
    private val nonceGenerator: () -> String = { RequestSigner.newNonce() }
) {

    @Throws(IOException::class)
    open fun validateBaseUrl(baseUrl: String) {
        val trimmed = baseUrl.trim()
        if (trimmed.startsWith("http://", ignoreCase = true)) {
            val uri = try {
                URI.create(trimmed)
            } catch (e: Exception) {
                throw IOException("Invalid URL: $baseUrl", e)
            }
            val host = uri.host ?: throw IOException("Missing host in URL: $baseUrl")
            if (!isPrivateOrTailscaleHost(host)) {
                throw IOException(
                    "Cleartext HTTP is strictly forbidden for public host '$host'. Use HTTPS or a private Tailscale/LAN host (100.64.0.0/10, 127.0.0.1, localhost, 10.x, 192.168.x, 172.16-31.x, *.local, *.home.arpa, *.home, *.lan, *.ts.net)."
                )
            }
        }
    }

    private fun isPrivateOrTailscaleHost(host: String): Boolean {
        val lowerHost = host.lowercase()
        if (lowerHost == "localhost" || lowerHost.endsWith(".localhost") || lowerHost.endsWith(".ts.net") || lowerHost == "ts.net") {
            return true
        }
        if (lowerHost == "::1" || lowerHost == "[::1]") {
            return true
        }
        // mDNS / Bonjour or router-DNS name such as "mac-mini.local" or
        // "mac-mini.home.arpa" (non-empty label before the suffix).
        if (isLocalCollectorName(lowerHost)) {
            return true
        }
        val parts = lowerHost.split(".")
        if (parts.size == 4 && parts.all { it.all { c -> c.isDigit() } }) {
            val o0 = parts[0].toIntOrNull() ?: return false
            val o1 = parts[1].toIntOrNull() ?: return false
            val o2 = parts[2].toIntOrNull() ?: return false
            val o3 = parts[3].toIntOrNull() ?: return false

            if (o0 in 0..255 && o1 in 0..255 && o2 in 0..255 && o3 in 0..255) {
                // Loopback 127.0.0.0/8
                if (o0 == 127) return true
                // Tailscale CGNAT 100.64.0.0/10 (100.64.x.x - 100.127.x.x)
                if (o0 == 100 && o1 in 64..127) return true
                // RFC1918 10.0.0.0/8
                if (o0 == 10) return true
                // RFC1918 172.16.0.0/12 (172.16.x.x - 172.31.x.x)
                if (o0 == 172 && o1 in 16..31) return true
                // RFC1918 192.168.0.0/16
                if (o0 == 192 && o1 == 168) return true
            }
        }
        return false
    }

    @Throws(IOException::class)
    open fun fetchQuota(
        baseUrl: String,
        token: String?,
        auth: CollectorAuth = CollectorAuth.BEARER
    ): QuotaSnapshot = execute(
        baseUrl = baseUrl,
        requestPath = QUOTA_PATH,
        method = "GET",
        auth = auth,
        token = token,
        body = null,
        operation = "fetch",
        emptyBodyMessage = "Empty body from collector"
    )

    @Throws(IOException::class)
    open fun triggerRefresh(
        baseUrl: String,
        token: String?,
        auth: CollectorAuth = CollectorAuth.BEARER
    ): QuotaSnapshot = execute(
        baseUrl = baseUrl,
        requestPath = REFRESH_PATH,
        method = "POST",
        auth = auth,
        token = token,
        body = EMPTY_JSON_BODY,
        operation = "refresh",
        emptyBodyMessage = "Empty body from refresh"
    )

    @Throws(IOException::class)
    open fun primeGrok(
        baseUrl: String,
        token: String?,
        auth: CollectorAuth = CollectorAuth.BEARER
    ): QuotaSnapshot = execute(
        baseUrl = baseUrl,
        requestPath = GROK_PRIME_PATH,
        method = "POST",
        auth = auth,
        token = token,
        body = EMPTY_JSON_BODY,
        operation = "Grok prime",
        emptyBodyMessage = "Empty body from prime"
    )

    @Throws(IOException::class)
    open fun updateActiveHours(
        baseUrl: String,
        token: String?,
        start: String,
        end: String,
        auth: CollectorAuth = CollectorAuth.BEARER
    ): QuotaSnapshot = execute(
        baseUrl = baseUrl,
        requestPath = ACTIVE_HOURS_PATH,
        method = "POST",
        auth = auth,
        token = token,
        body = """{"activeHoursStart":"$start","activeHoursEnd":"$end"}"""
            .toRequestBody(JSON_MEDIA_TYPE),
        operation = "active hours sync",
        emptyBodyMessage = "Empty body from active hours update"
    )

    private fun execute(
        baseUrl: String,
        requestPath: String,
        method: String,
        auth: CollectorAuth,
        token: String?,
        body: RequestBody?,
        operation: String,
        emptyBodyMessage: String
    ): QuotaSnapshot {
        validateBaseUrl(baseUrl)
        val cleanUrl = baseUrl.trimEnd('/') + requestPath
        val requestBuilder = Request.Builder().url(cleanUrl)
        if (body != null) {
            requestBuilder.post(body)
        } else {
            requestBuilder.get()
        }

        val httpClient = if (auth == CollectorAuth.SIGNED) lanClient else bearerClient
        when (auth) {
            CollectorAuth.BEARER -> {
                if (!token.isNullOrBlank()) {
                    requestBuilder.addHeader("Authorization", "Bearer $token")
                }
                return httpClient.newCall(requestBuilder.build()).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw IOException("${transportLabel(auth)} HTTP $operation error: HTTP ${response.code}")
                    }
                    val bodyString = response.body?.string() ?: throw IOException(emptyBodyMessage)
                    json.decodeFromString<QuotaSnapshot>(bodyString)
                }
            }
            CollectorAuth.SIGNED -> {
                // Never send an unsigned LAN request or attach Authorization on this
                // path: only the single-use, path-bound signature leaves the phone.
                val signedToken = token?.takeIf { it.isNotBlank() }
                    ?: throw IOException("LAN response signature verification failed")
                val requestNonce = nonceGenerator()
                requestBuilder.addHeader(
                    RequestSigner.HEADER_NAME,
                    RequestSigner.headerValue(
                        token = signedToken,
                        method = method,
                        path = RequestSigner.requestPath(cleanUrl),
                        epochSeconds = clockMillis() / 1000L,
                        nonceHex = requestNonce
                    )
                )

                return httpClient.newCall(requestBuilder.build()).execute().use { response ->
                    // Read raw wire bytes once and authenticate them BEFORE checking
                    // status or parsing JSON, so a MITM cannot forge errors or snapshots.
                    val rawBytes = response.body?.bytes() ?: ByteArray(0)
                    if (!RequestSigner.verifyResponseSignature(
                            token = signedToken,
                            nonceHex = requestNonce,
                            statusCode = response.code,
                            bodyBytes = rawBytes,
                            signatureHeader = response.header(RequestSigner.RESPONSE_HEADER_NAME)
                        )
                    ) {
                        throw IOException("LAN response signature verification failed")
                    }
                    if (!response.isSuccessful) {
                        throw IOException("${transportLabel(auth)} HTTP $operation error: HTTP ${response.code}")
                    }
                    if (rawBytes.isEmpty()) {
                        throw IOException(emptyBodyMessage)
                    }
                    json.decodeFromString<QuotaSnapshot>(rawBytes.toString(Charsets.UTF_8))
                }
            }
        }
    }

    /**
     * Signs the path exactly as the collector sees it: the URI path of the final URL,
     * without query string or fragment.
     */
    private fun transportLabel(auth: CollectorAuth): String =
        if (auth == CollectorAuth.SIGNED) "LAN" else "Tailscale"

    private val EMPTY_JSON_BODY: RequestBody = "".toRequestBody(JSON_MEDIA_TYPE)

    companion object {
        private const val QUOTA_PATH = "/v1/quota"
        private const val REFRESH_PATH = "/v1/quota/refresh"
        private const val GROK_PRIME_PATH = "/v1/grok/prime"
        private const val ACTIVE_HOURS_PATH = "/v1/config/active-hours"
        private val JSON_MEDIA_TYPE = "application/json".toMediaType()

        fun defaultBearerClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(CollectorTimeouts.CONNECT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .readTimeout(CollectorTimeouts.READ_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .writeTimeout(CollectorTimeouts.WRITE_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            // A local name can be typed into the Tailscale URL field too, so both
            // clients refuse a public resolution for local names.
            .dns(LocalNameGuardedDns(Dns.SYSTEM))
            .build()

        fun defaultLanClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(CollectorTimeouts.CONNECT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .readTimeout(CollectorTimeouts.READ_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .writeTimeout(CollectorTimeouts.WRITE_TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .dns(LocalNameGuardedDns(Dns.SYSTEM))
            .build()
    }
}
