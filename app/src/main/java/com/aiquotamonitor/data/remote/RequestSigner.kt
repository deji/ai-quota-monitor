package com.aiquotamonitor.data.remote

import java.net.URI
import java.security.SecureRandom
import java.util.Locale
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Pure-Kotlin HMAC request signing for the cleartext home-LAN collector path.
 *
 * The bearer token must never travel over the home Wi-Fi in the clear, so LAN requests
 * are signed instead of authenticated with `Authorization: Bearer`. The signature binds
 * one method, one path, one timestamp, and one nonce:
 *
 * ```
 * X-AQM-Signature: t=<unix-seconds>,n=<32-hex nonce>,s=<hex HMAC-SHA256>
 * HMAC message: "<METHOD>\n<path>\n<t>\n<n>"
 * HMAC key:     token.trim() as UTF-8 bytes
 * ```
 *
 * The collector checks `|now - t| <= 120s` and rejects a replayed nonce inside that
 * window. A hostile Wi-Fi therefore only ever observes a single-use, path-bound,
 * short-lived signature — never the token itself. Contract vectors are asserted in both
 * the app JUnit suite and the collector test suite.
 */
object RequestSigner {

    const val HEADER_NAME: String = "X-AQM-Signature"

    private const val HMAC_ALGORITHM = "HmacSHA256"
    private const val NONCE_BYTE_COUNT = 16

    /**
     * Lowercase hex HMAC-SHA256 of `"<METHOD>\n<path>\n<epochSeconds>\n<nonceHex>"`.
     *
     * @param path request path **without** the query string, e.g. `/v1/quota`.
     */
    fun sign(
        token: String,
        method: String,
        path: String,
        epochSeconds: Long,
        nonceHex: String
    ): String {
        val mac = Mac.getInstance(HMAC_ALGORITHM)
        mac.init(SecretKeySpec(token.trim().toByteArray(Charsets.UTF_8), HMAC_ALGORITHM))
        val message = "${method.uppercase(Locale.ROOT)}\n$path\n$epochSeconds\n$nonceHex"
        return mac.doFinal(message.toByteArray(Charsets.UTF_8)).toHex()
    }

    /** Full header value for a known timestamp and nonce. */
    fun headerValue(
        token: String,
        method: String,
        path: String,
        epochSeconds: Long,
        nonceHex: String
    ): String = "t=$epochSeconds,n=$nonceHex,s=${sign(token, method, path, epochSeconds, nonceHex)}"

    /**
     * Header value for a live request: the timestamp comes from [clockMillis] and the
     * nonce from [nonceGenerator], so both are injectable in tests.
     */
    fun headerValue(
        token: String,
        method: String,
        path: String,
        clockMillis: () -> Long,
        nonceGenerator: () -> String = { newNonce() }
    ): String = headerValue(
        token = token,
        method = method,
        path = path,
        epochSeconds = clockMillis() / 1000L,
        nonceHex = nonceGenerator()
    )

    /** 16 cryptographically random bytes as 32 lowercase hex characters. */
    fun newNonce(random: SecureRandom = SecureRandom()): String {
        val bytes = ByteArray(NONCE_BYTE_COUNT)
        random.nextBytes(bytes)
        return bytes.toHex()
    }

    /** Path component of [url] only; query strings and fragments are never signed. */
    fun requestPath(url: String): String {
        val path = try {
            URI.create(url.trim()).path
        } catch (_: Exception) {
            null
        }
        return if (path.isNullOrEmpty()) "/" else path
    }

    private fun ByteArray.toHex(): String {
        val out = StringBuilder(size * 2)
        for (byte in this) {
            val value = byte.toInt() and 0xFF
            out.append(HEX_DIGITS[value ushr 4])
            out.append(HEX_DIGITS[value and 0x0F])
        }
        return out.toString()
    }

    private val HEX_DIGITS = "0123456789abcdef".toCharArray()
}
