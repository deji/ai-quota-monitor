package com.aiquotamonitor.data

import com.aiquotamonitor.data.local.SeedData
import com.aiquotamonitor.data.remote.CollectorAuth
import com.aiquotamonitor.data.remote.LocalNameGuardedDns
import com.aiquotamonitor.data.remote.PrivateAddressDns
import com.aiquotamonitor.data.remote.RequestSigner
import com.aiquotamonitor.data.remote.TailscaleApiClient
import com.aiquotamonitor.domain.model.QuotaSnapshot
import java.io.IOException
import java.net.InetAddress
import java.net.UnknownHostException
import kotlinx.serialization.json.Json
import okhttp3.Dns
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class TailscaleApiClientTest {

    private val client = TailscaleApiClient()

    private val contractToken = "test-token-0000"
    private val contractNonce = "00112233445566778899aabbccddeeff"
    private val json = Json { ignoreUnknownKeys = true }
    private val snapshot = SeedData.createSeedSnapshot()
    private val snapshotBody: ByteArray = json.encodeToString(
        QuotaSnapshot.serializer(),
        snapshot
    ).toByteArray(Charsets.UTF_8)

    private fun address(vararg octets: Int): InetAddress =
        InetAddress.getByAddress(octets.map { it.toByte() }.toByteArray())

    private fun dnsReturning(vararg addresses: InetAddress): Dns = object : Dns {
        override fun lookup(hostname: String): List<InetAddress> = addresses.toList()
    }

    @Test
    fun testValidPrivateAndTailscaleUrlsSucceed() {
        val validUrls = listOf(
            "http://127.0.0.1:8080",
            "http://localhost:8080",
            "http://app.localhost:8080",
            "http://100.64.0.1:8080",
            "http://100.115.92.2:8080",
            "http://100.127.255.255:8080",
            "http://node.ts.net:8080",
            "http://device.magic-dns.ts.net:8080",
            "http://10.0.0.1:8080",
            "http://192.168.1.100:8080",
            "http://172.16.0.1:8080",
            "http://172.31.255.255:8080",
            "http://mac-mini.local:8741",
            "http://MAC-MINI.LOCAL:8741",
            "http://mac-mini.home.arpa:8741",
            "http://MAC-MINI.HOME.ARPA:8741",
            "http://collector.home:8741",
            "http://Collector.Home:8741",
            "http://collector.lan:8741",
            "http://COLLECTOR.LAN:8741",
            "https://api.github.com",
            "https://example.com:8080"
        )

        for (url in validUrls) {
            try {
                client.validateBaseUrl(url)
            } catch (e: Exception) {
                fail("Expected valid URL '$url' to succeed, but threw ${e.javaClass.simpleName}: ${e.message}")
            }
        }
    }

    @Test
    fun testPublicCleartextUrlsThrowIOException() {
        val invalidUrls = listOf(
            "http://example.com",
            "http://8.8.8.8:8080",
            "http://100.128.0.1:8080", // Outside CGNAT 100.64.0.0/10
            "http://172.32.0.1:8080",  // Outside RFC1918 172.16.0.0/12
            "http://public.service.org",
            "http://mac-mini.local.evil.example.com", // `.local` must be the final label
            "http://evil.homeexample.com", // `home` must be a suffix, not a label prefix
            "http://collector.home.example.com", // `.home` must be the final label
            "http://collector.lan.example.com", // `.lan` must be the final label
            "http://home.arpa", // needs a non-empty label before the suffix
            "http://.home.arpa",
            "http://.lan",
            "http://local:8741"
        )

        for (url in invalidUrls) {
            try {
                client.validateBaseUrl(url)
                fail("Expected invalid cleartext URL '$url' to throw IOException, but it succeeded")
            } catch (_: IOException) {
                // Expected
            }
        }
    }

    // ---- LAN DNS guard: a `.local` name can never resolve to a public address ----

    @Test
    fun lanDnsAllowsPrivateLoopbackAndLinkLocalAddresses() {
        val dns = PrivateAddressDns(
            dnsReturning(address(192, 168, 1, 20), address(10, 0, 0, 5), address(127, 0, 0, 1), address(169, 254, 1, 1))
        )

        val resolved = dns.lookup("mac-mini.local")

        assertEquals(4, resolved.size)
    }

    @Test
    fun lanDnsRejectsPublicResolvedAddress() {
        val dns = PrivateAddressDns(dnsReturning(address(8, 8, 8, 8)))

        try {
            dns.lookup("mac-mini.local")
            fail("A public LAN resolution must be refused")
        } catch (_: UnknownHostException) {
            // Expected
        }
    }

    @Test
    fun lanDnsRejectsMixedPrivateAndPublicResolution() {
        val dns = PrivateAddressDns(dnsReturning(address(192, 168, 1, 20), address(203, 0, 113, 7)))

        try {
            dns.lookup("mac-mini.local")
            fail("One public address is enough to refuse the whole LAN resolution")
        } catch (_: UnknownHostException) {
            // Expected
        }
    }

    @Test
    fun lanDnsRejectsEmptyResolution() {
        val dns = PrivateAddressDns(dnsReturning())

        try {
            dns.lookup("mac-mini.local")
            fail("An empty LAN resolution must be refused")
        } catch (_: UnknownHostException) {
            // Expected
        }
    }

    // ---- Local-name DNS guard: router-DNS names get the same private-only treatment ----

    @Test
    fun localNameGuardAppliesPrivateDnsToEveryLocalSuffix() {
        for (host in listOf("mac-mini.home.arpa", "collector.home", "collector.lan", "mac-mini.local")) {
            val dns = LocalNameGuardedDns(dnsReturning(address(8, 8, 8, 8)))

            try {
                dns.lookup(host)
                fail("A public resolution for '$host' must be refused")
            } catch (_: UnknownHostException) {
                // Expected
            }
        }
    }

    @Test
    fun localNameGuardRefusesPublicResolutionForTrailingDotNames() {
        for (host in listOf("mac-mini.local.", "mac-mini.home.arpa.", "COLLECTOR.LAN.")) {
            val dns = LocalNameGuardedDns(dnsReturning(address(8, 8, 8, 8)))
            try {
                dns.lookup(host)
                fail("A public resolution for '$host' must be refused")
            } catch (_: UnknownHostException) {
                // Expected
            }
        }
    }

    @Test
    fun bothDefaultClientsInstallTheLocalNameGuard() {
        assertTrue(TailscaleApiClient.defaultBearerClient().dns is LocalNameGuardedDns)
        assertTrue(TailscaleApiClient.defaultLanClient().dns is LocalNameGuardedDns)
    }

    @Test
    fun localNameGuardAllowsPrivateResolution() {
        val dns = LocalNameGuardedDns(dnsReturning(address(192, 168, 1, 20)))

        assertEquals(1, dns.lookup("mac-mini.home.arpa").size)
        assertEquals(1, dns.lookup("collector.home").size)
        assertEquals(1, dns.lookup("collector.lan").size)
        assertEquals(1, dns.lookup("mac-mini.local").size)
    }

    @Test
    fun localNameGuardDelegatesNonLocalNamesSoTailscaleMagicDnsStillWorks() {
        // 100.64/10 is Tailscale CGNAT, not site-local, so it must be delegated untouched.
        val tailscale = address(100, 101, 102, 103)
        val dns = LocalNameGuardedDns(dnsReturning(tailscale))

        assertEquals(listOf(tailscale), dns.lookup("device.magic-dns.ts.net"))
    }

    // ---- LAN response authentication (X-AQM-Response-Signature) ----

    @Test
    fun signedLanResponseWithValidSignatureDecodesSnapshot() {
        var captured: Request? = null
        val lanClient = stubClient(onRequest = { captured = it })
        val api = apiClient(lanClient)

        val result = api.fetchQuota(
            baseUrl = "http://192.168.1.20:8741",
            token = contractToken,
            auth = CollectorAuth.SIGNED
        )

        assertEquals(snapshot, result)
        val request = captured!!
        assertNull("The token must never travel over the LAN", request.header("Authorization"))
        assertTrue(request.header(RequestSigner.HEADER_NAME)!!.contains("n=$contractNonce"))
    }

    @Test
    fun signedLanResponseWithoutSignatureHeaderIsRejected() {
        val lanClient = stubClient(signatureFor = { _, _, _ -> null })

        assertLanSignatureRejected(lanClient)
    }

    @Test
    fun tamperedLanBodyValidForgedJsonIsRejectedBeforeParsing() {
        val forgedBody = json.encodeToString(
            QuotaSnapshot.serializer(),
            snapshot.copy(host = "forged-lan-host")
        ).toByteArray(Charsets.UTF_8)
        val lanClient = stubClient(
            bodyBytes = forgedBody,
            signatureFor = { nonce, status, _ ->
                RequestSigner.computeResponseSignature(contractToken, nonce, status, snapshotBody)
            }
        )

        assertLanSignatureRejected(lanClient)
    }

    @Test
    fun tamperedLanBodyMalformedNonJsonIsRejectedAsSignatureFailure() {
        val lanClient = stubClient(
            bodyBytes = "not-json-at-all".toByteArray(Charsets.UTF_8),
            signatureFor = { nonce, status, _ ->
                RequestSigner.computeResponseSignature(contractToken, nonce, status, snapshotBody)
            }
        )

        assertLanSignatureRejected(lanClient)
    }

    @Test
    fun replayedOrWrongNonceLanResponseIsRejected() {
        val lanClient = stubClient(
            signatureFor = { _, status, body ->
                RequestSigner.computeResponseSignature(
                    contractToken,
                    "ff".repeat(16),
                    status,
                    body
                )
            }
        )

        assertLanSignatureRejected(lanClient)
    }

    @Test
    fun tamperedStatusLanResponseIsRejected() {
        val lanClient = stubClient(
            statusCode = 200,
            signatureFor = { nonce, status, body ->
                RequestSigner.computeResponseSignature(
                    contractToken,
                    nonce,
                    status + 1,
                    body
                )
            }
        )

        assertLanSignatureRejected(lanClient)
    }

    @Test
    fun unsignedLanErrorResponsesAreRejectedAsSignatureFailure() {
        for (statusCode in listOf(401, 500)) {
            val errorBody = """{"error":"unsigned"}""".toByteArray(Charsets.UTF_8)
            val lanClient = stubClient(
                statusCode = statusCode,
                bodyBytes = errorBody,
                signatureFor = { _, _, _ -> null }
            )
            assertLanSignatureRejected(lanClient)
        }
    }

    @Test
    fun signedLanErrorResponseThrowsNormalHttpErrorAfterVerification() {
        val errorBody = """{"error":"boom"}""".toByteArray(Charsets.UTF_8)
        val lanClient = stubClient(statusCode = 500, bodyBytes = errorBody)
        val api = apiClient(lanClient)

        try {
            api.fetchQuota(
                baseUrl = "http://192.168.1.20:8741",
                token = contractToken,
                auth = CollectorAuth.SIGNED
            )
            fail("Expected HTTP 500 error")
        } catch (e: IOException) {
            assertEquals("LAN HTTP fetch error: HTTP 500", e.message)
        }
    }

    @Test
    fun signedLanRequestWithBlankTokenFailsClosedWithoutSendingRequest() {
        var sentRequests = 0
        val lanClient = stubClient(onRequest = { sentRequests++ })

        for (token in listOf<String?>(null, "", "   ")) {
            val api = apiClient(lanClient)
            try {
                api.fetchQuota(
                    baseUrl = "http://192.168.1.20:8741",
                    token = token,
                    auth = CollectorAuth.SIGNED
                )
                fail("Expected blank signed token to fail closed")
            } catch (e: IOException) {
                assertEquals("LAN response signature verification failed", e.message)
            }
        }
        assertEquals("Unsigned LAN requests must never be sent", 0, sentRequests)
    }

    @Test
    fun bearerTailscaleResponseWithoutSignatureHeaderStillSucceeds() {
        var captured: Request? = null
        val bearerClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val request = chain.request()
                captured = request
                Response.Builder()
                    .request(request)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body(snapshotBody.toResponseBody("application/json".toMediaType()))
                    .build()
            }
            .build()
        val api = TailscaleApiClient(
            bearerClient = bearerClient,
            lanClient = OkHttpClient(),
            json = json
        )

        val result = api.fetchQuota(
            baseUrl = "http://100.64.0.1:8741",
            token = contractToken,
            auth = CollectorAuth.BEARER
        )

        assertEquals(snapshot, result)
        val request = captured!!
        assertEquals("Bearer $contractToken", request.header("Authorization"))
        assertNull(request.header(RequestSigner.HEADER_NAME))
        assertNull(request.header(RequestSigner.RESPONSE_HEADER_NAME))
    }

    private fun apiClient(lanClient: OkHttpClient): TailscaleApiClient =
        TailscaleApiClient(
            bearerClient = OkHttpClient(),
            lanClient = lanClient,
            json = json,
            clockMillis = { 1_700_000_000_000L },
            nonceGenerator = { contractNonce }
        )

    private fun nonceFromRequest(request: Request): String {
        val header = request.header(RequestSigner.HEADER_NAME) ?: return ""
        return header.split(",")
            .mapNotNull { chunk ->
                val pieces = chunk.split("=", limit = 2)
                if (pieces.size == 2 && pieces[0].trim() == "n") pieces[1].trim() else null
            }
            .firstOrNull()
            ?: ""
    }

    private fun stubClient(
        statusCode: Int = 200,
        bodyBytes: ByteArray = snapshotBody,
        signatureFor: (nonce: String, status: Int, body: ByteArray) -> String? = { nonce, status, body ->
            RequestSigner.computeResponseSignature(contractToken, nonce, status, body)
        },
        onRequest: (Request) -> Unit = {}
    ): OkHttpClient = OkHttpClient.Builder()
        .addInterceptor { chain ->
            val request = chain.request()
            onRequest(request)
            val nonce = nonceFromRequest(request)
            val builder = Response.Builder()
                .request(request)
                .protocol(Protocol.HTTP_1_1)
                .code(statusCode)
                .message("stub")
                .body(bodyBytes.toResponseBody("application/json".toMediaType()))
            signatureFor(nonce, statusCode, bodyBytes)?.let { signature ->
                builder.header(RequestSigner.RESPONSE_HEADER_NAME, signature)
            }
            builder.build()
        }
        .build()

    private fun assertLanSignatureRejected(
        lanClient: OkHttpClient,
        token: String? = contractToken,
        forbidden: List<String> = listOf(contractToken)
    ) {
        val api = apiClient(lanClient)
        try {
            api.fetchQuota(
                baseUrl = "http://192.168.1.20:8741",
                token = token,
                auth = CollectorAuth.SIGNED
            )
            fail("Expected LAN response signature verification failure")
        } catch (e: IOException) {
            assertEquals("LAN response signature verification failed", e.message)
            for (secret in forbidden) {
                assertFalse("Error message must not leak $secret", e.message!!.contains(secret))
            }
        }
    }
}
