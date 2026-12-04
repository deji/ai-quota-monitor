package com.aiquotamonitor.data

import com.aiquotamonitor.data.remote.PrivateAddressDns
import com.aiquotamonitor.data.remote.TailscaleApiClient
import java.io.IOException
import java.net.InetAddress
import java.net.UnknownHostException
import okhttp3.Dns
import org.junit.Assert.assertEquals
import org.junit.Assert.fail
import org.junit.Test

class TailscaleApiClientTest {

    private val client = TailscaleApiClient()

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
}
