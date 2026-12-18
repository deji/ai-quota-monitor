package com.aiquotamonitor.data.remote

import com.aiquotamonitor.data.local.SeedData
import com.aiquotamonitor.domain.model.QuotaSnapshot
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RequestSignerTest {

    /** Shared with the collector test suite; both sides must produce this exact hex. */
    private val contractToken = "test-token-0000"
    private val contractMethod = "GET"
    private val contractPath = "/v1/quota"
    private val contractEpochSeconds = 1_700_000_000L
    private val contractNonce = "00112233445566778899aabbccddeeff"
    private val contractSignature =
        "cdf107c8de97ba1ded8fa4808491e004f4f40991c84463876f6fa293eae1aa38"

    /** Shared response contract vector: nonce, status 200, body `{"ok":true}`. */
    private val responseContractStatus = 200
    private val responseContractBody = """{"ok":true}""".toByteArray(Charsets.UTF_8)
    private val responseContractSignature =
        "8fe8440ef9df5ec9f9f2ce31be6e506510e49a06a05494ee00c5ed367644294e"

    @Test
    fun contractVectorMatchesCollector() {
        assertEquals(
            contractSignature,
            RequestSigner.sign(
                token = contractToken,
                method = contractMethod,
                path = contractPath,
                epochSeconds = contractEpochSeconds,
                nonceHex = contractNonce
            )
        )
    }

    @Test
    fun headerValueUsesTNsFields() {
        val header = RequestSigner.headerValue(
            token = contractToken,
            method = contractMethod,
            path = contractPath,
            epochSeconds = contractEpochSeconds,
            nonceHex = contractNonce
        )
        assertEquals("t=1700000000,n=$contractNonce,s=$contractSignature", header)
    }

    @Test
    fun responseContractVectorMatchesCollector() {
        assertEquals(
            responseContractSignature,
            RequestSigner.computeResponseSignature(
                token = contractToken,
                nonceHex = contractNonce,
                statusCode = responseContractStatus,
                bodyBytes = responseContractBody
            )
        )
        assertTrue(
            RequestSigner.verifyResponseSignature(
                token = contractToken,
                nonceHex = contractNonce,
                statusCode = responseContractStatus,
                bodyBytes = responseContractBody,
                signatureHeader = responseContractSignature
            )
        )
        assertTrue(
            RequestSigner.verifyResponseSignature(
                token = "  $contractToken\n",
                nonceHex = contractNonce,
                statusCode = responseContractStatus,
                bodyBytes = responseContractBody,
                signatureHeader = "  $responseContractSignature  "
            )
        )
    }

    @Test
    fun responseSignatureBindsTokenNonceStatusAndBody() {
        val base = responseContractSignature
        assertNotEquals(
            base,
            RequestSigner.computeResponseSignature(
                "other-token-0000", contractNonce, 200, responseContractBody
            )
        )
        assertNotEquals(
            base,
            RequestSigner.computeResponseSignature(
                contractToken, "ff".repeat(16), 200, responseContractBody
            )
        )
        assertNotEquals(
            base,
            RequestSigner.computeResponseSignature(
                contractToken, contractNonce, 201, responseContractBody
            )
        )
        assertNotEquals(
            base,
            RequestSigner.computeResponseSignature(
                contractToken, contractNonce, 200, """{"ok":false}""".toByteArray(Charsets.UTF_8)
            )
        )
    }

    @Test
    fun verifyResponseSignatureRejectsMismatchesAndMalformedHeaders() {
        val token = contractToken
        val nonce = contractNonce
        val status = responseContractStatus
        val body = responseContractBody

        assertFalse(
            "wrong nonce",
            RequestSigner.verifyResponseSignature(
                token, "ff".repeat(16), status, body, responseContractSignature
            )
        )
        assertFalse(
            "wrong status",
            RequestSigner.verifyResponseSignature(
                token, nonce, 201, body, responseContractSignature
            )
        )
        assertFalse(
            "tampered body",
            RequestSigner.verifyResponseSignature(
                token, nonce, status, """{"ok":false}""".toByteArray(Charsets.UTF_8),
                responseContractSignature
            )
        )
        assertFalse(
            "uppercase hex",
            RequestSigner.verifyResponseSignature(
                token, nonce, status, body, responseContractSignature.uppercase()
            )
        )
        assertFalse(
            "short hex",
            RequestSigner.verifyResponseSignature(
                token, nonce, status, body, responseContractSignature.dropLast(1)
            )
        )
        assertFalse(
            "malformed hex",
            RequestSigner.verifyResponseSignature(
                token, nonce, status, body, "z" + responseContractSignature.drop(1)
            )
        )
        assertFalse(
            "blank token",
            RequestSigner.verifyResponseSignature(
                "   ", nonce, status, body, responseContractSignature
            )
        )
        assertFalse(
            "missing header",
            RequestSigner.verifyResponseSignature(token, nonce, status, body, null)
        )
        assertFalse(
            "blank header",
            RequestSigner.verifyResponseSignature(token, nonce, status, body, "   ")
        )
    }

    @Test
    fun tokenIsTrimmedAndMethodUppercased() {
        assertEquals(
            contractSignature,
            RequestSigner.sign(
                token = "  test-token-0000\n",
                method = "get",
                path = contractPath,
                epochSeconds = contractEpochSeconds,
                nonceHex = contractNonce
            )
        )
    }

    @Test
    fun nonceIsSixteenRandomBytesAsThirtyTwoLowercaseHexChars() {
        val nonce = RequestSigner.newNonce()
        assertEquals(32, nonce.length)
        assertEquals(nonce.lowercase(), nonce)
        org.junit.Assert.assertTrue(nonce.all { it in "0123456789abcdef" })
        org.junit.Assert.assertTrue(nonce != RequestSigner.newNonce())
    }

    @Test
    fun requestPathDropsQueryStringAndHandlesBareHost() {
        assertEquals("/v1/quota", RequestSigner.requestPath("http://192.168.1.20:8741/v1/quota?x=1"))
        assertEquals("/v1/config/active-hours", RequestSigner.requestPath("http://10.0.0.5:8741/v1/config/active-hours"))
        assertEquals("/", RequestSigner.requestPath("http://192.168.1.20:8741"))
    }

    @Test
    fun signedRequestCarriesSignatureAndNoAuthorizationHeader() {
        val capture = RequestCapture()
        val client = TailscaleApiClient(
            bearerClient = capture.okHttpClient(),
            lanClient = capture.okHttpClient(),
            json = Json { ignoreUnknownKeys = true },
            clockMillis = { contractEpochSeconds * 1000L },
            nonceGenerator = { contractNonce }
        )

        client.fetchQuota(
            baseUrl = "http://192.168.1.20:8741",
            token = contractToken,
            auth = CollectorAuth.SIGNED
        )

        val request = capture.request
        assertEquals("GET", request.method)
        assertEquals("/v1/quota", request.url.encodedPath)
        assertEquals("t=1700000000,n=$contractNonce,s=$contractSignature", request.header(RequestSigner.HEADER_NAME))
        assertNull("The token must never travel over the LAN", request.header("Authorization"))
    }

    @Test
    fun signedPostBindsItsOwnMethodAndPath() {
        val capture = RequestCapture()
        val client = TailscaleApiClient(
            bearerClient = capture.okHttpClient(),
            lanClient = capture.okHttpClient(),
            json = Json { ignoreUnknownKeys = true },
            clockMillis = { contractEpochSeconds * 1000L },
            nonceGenerator = { contractNonce }
        )

        client.triggerRefresh(
            baseUrl = "http://192.168.1.20:8741",
            token = contractToken,
            auth = CollectorAuth.SIGNED
        )

        val request = capture.request
        val expected = RequestSigner.sign(
            token = contractToken,
            method = "POST",
            path = "/v1/quota/refresh",
            epochSeconds = contractEpochSeconds,
            nonceHex = contractNonce
        )
        assertEquals("POST", request.method)
        assertEquals("t=1700000000,n=$contractNonce,s=$expected", request.header(RequestSigner.HEADER_NAME))
        assertNull(request.header("Authorization"))
    }

    @Test
    fun bearerRequestStillUsesAuthorizationAndNoSignature() {
        val capture = RequestCapture()
        val client = TailscaleApiClient(
            bearerClient = capture.okHttpClient(),
            lanClient = capture.okHttpClient(),
            json = Json { ignoreUnknownKeys = true }
        )

        client.fetchQuota(
            baseUrl = "http://100.64.0.1:8741",
            token = contractToken,
            auth = CollectorAuth.BEARER
        )

        assertEquals("Bearer $contractToken", capture.request.header("Authorization"))
        assertNull(capture.request.header(RequestSigner.HEADER_NAME))
    }

    /**
     * Records the outgoing request and answers with the demo snapshot JSON, signing
     * the response for whatever `n=<nonce>` the signed request carried.
     */
    private inner class RequestCapture {
        lateinit var request: Request
        private val body: String = Json.encodeToString(
            QuotaSnapshot.serializer(),
            SeedData.createSeedSnapshot()
        )

        fun okHttpClient(): OkHttpClient = OkHttpClient.Builder()
            .addInterceptor { chain ->
                request = chain.request()
                val bodyBytes = body.toByteArray(Charsets.UTF_8)
                val builder = Response.Builder()
                    .request(request)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body(bodyBytes.toResponseBody("application/json".toMediaType()))
                request.header(RequestSigner.HEADER_NAME)
                    ?.let(::nonceFromSignatureHeader)
                    ?.let { nonce ->
                        builder.header(
                            RequestSigner.RESPONSE_HEADER_NAME,
                            RequestSigner.computeResponseSignature(
                                token = contractToken,
                                nonceHex = nonce,
                                statusCode = 200,
                                bodyBytes = bodyBytes
                            )
                        )
                    }
                builder.build()
            }
            .build()

        private fun nonceFromSignatureHeader(header: String): String? =
            header.split(",")
                .mapNotNull { chunk ->
                    val pieces = chunk.split("=", limit = 2)
                    if (pieces.size == 2 && pieces[0].trim() == "n") pieces[1].trim() else null
                }
                .firstOrNull()
    }
}
