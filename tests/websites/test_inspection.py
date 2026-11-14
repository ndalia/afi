from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import socket
import ssl
import threading
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from gateway.websites.inspection import (
    FetchResponse, MAX_BODY, PinnedHTTPSConnection, ResolvedTarget,
    inspect_website, pinned_fetch,
)


def answers(*addresses):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM,
             socket.IPPROTO_TCP, "", (ip, 443)) for ip in addresses]


def public_dns(host, port, **kwargs):
    return answers("93.184.216.34")


def html(body=b"<title>Example store</title>"):
    return FetchResponse(200, {"content-type": "text/html; charset=utf-8"}, body)


class WebsiteInspectionTests(TestCase):
    def test_valueless_public_metadata_does_not_crash_inspection(self):
        report = inspect_website("https://example.com", resolver=public_dns,
            fetcher=Mock(return_value=html(b"<meta name><link rel><link type><script src></script><title>Store</title>")))
        self.assertTrue(report["reachable"])
        self.assertEqual(report["title"], "Store")
        self.assertIsNone(report["error"])

    def test_public_evidence_is_bounded_and_never_connection_readiness(self):
        fetch = Mock(return_value=html(b'''<title> Example Store </title>
            <meta name="description" content="Public products">
            <meta name="generator" content="Shopify">
            <link rel="service-desc" href="/api/openapi.json">
            <link rel="mcp" href="https://tools.example.com/mcp/">
            <script>fetch('/private/orders', {credentials:'include'})</script>'''))
        report = inspect_website("https://example.com", resolver=public_dns, fetcher=fetch)
        self.assertEqual(report["status"], "integration_candidate")
        self.assertEqual(report["title"], "Example Store")
        self.assertEqual(report["normalized_url"], "https://example.com/")
        self.assertEqual(report["platform_hints"][0]["confidence"], "hint_only")
        self.assertEqual(len(report["integration_candidates"]), 2)
        self.assertTrue(all(not item["fetched"] for item in report["integration_candidates"]))
        self.assertFalse(report["private_access"])
        self.assertFalse(report["write_ready"])
        self.assertTrue(report["public_inspection_only"])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0].ip, "93.184.216.34")

    def test_invalid_destinations_do_not_reach_dns_or_transport(self):
        for url in ("http://example.com", "file:///etc/passwd", "https://example.com:8443/",
                    "https://token@example.com/", "https://example.com/?token=secret",
                    "https://example.com/#fragment", "https://example.com/\nInjected: x",
                    "https://example.com/" + "a" * 2048):
            with self.subTest(url=url):
                resolver, fetcher = Mock(), Mock()
                report = inspect_website(url, resolver=resolver, fetcher=fetcher)
                self.assertEqual(report["error"]["code"], "invalid_url")
                resolver.assert_not_called()
                fetcher.assert_not_called()

    def test_private_and_mixed_dns_answers_are_rejected(self):
        for ips in (("127.0.0.1",), ("10.0.0.1",), ("169.254.169.254",), ("::1",),
                    ("fc00::1",), ("::ffff:127.0.0.1",), ("224.0.0.1",),
                    ("93.184.216.34", "192.168.1.2")):
            with self.subTest(ips=ips):
                fetch = Mock()
                report = inspect_website("https://example.com", resolver=lambda *a, **k: answers(*ips), fetcher=fetch)
                self.assertEqual(report["error"]["code"], "destination_blocked")
                fetch.assert_not_called()

    def test_redirect_revalidates_dns_before_next_contact(self):
        calls = []
        def resolver(host, port, **kwargs):
            calls.append(host)
            return answers("93.184.216.34" if host == "example.com" else "127.0.0.1")
        fetch = Mock(return_value=FetchResponse(302, {"location": "https://internal.example/"}, b""))
        report = inspect_website("https://example.com", resolver=resolver, fetcher=fetch)
        self.assertEqual(calls, ["example.com", "internal.example"])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(report["error"]["code"], "destination_blocked")

    def test_redirects_are_pinned_again_and_have_a_fixed_limit(self):
        seen = []
        def fetch(target, **kwargs):
            seen.append(target)
            return FetchResponse(302, {"location": f"/hop-{len(seen)}"}, b"")
        report = inspect_website("https://example.com", resolver=public_dns, fetcher=fetch)
        self.assertEqual(report["error"]["code"], "too_many_redirects")
        self.assertEqual(len(seen), 4)
        self.assertTrue(all(target.ip == "93.184.216.34" for target in seen))

    def test_loop_and_unsafe_redirect_are_rejected(self):
        for location, code in (("/", "redirect_loop"), ("http://example.com/", "invalid_url")):
            with self.subTest(location=location):
                fetch = Mock(return_value=FetchResponse(301, {"location": location}, b""))
                report = inspect_website("https://example.com", resolver=public_dns, fetcher=fetch)
                self.assertEqual(report["error"]["code"], code)
                self.assertEqual(fetch.call_count, 1)

    def test_same_hostname_rebinding_on_redirect_is_blocked(self):
        resolver = Mock(side_effect=[answers("93.184.216.34"), answers("10.0.0.1")])
        fetch = Mock(return_value=FetchResponse(302, {"location": "/next"}, b""))
        report = inspect_website("https://example.com/", resolver=resolver, fetcher=fetch)
        self.assertEqual(report["error"]["code"], "destination_blocked")
        self.assertEqual(resolver.call_count, 2)
        self.assertEqual(fetch.call_count, 1)

    def test_declared_credential_urls_are_not_returned_or_fetched(self):
        fetch = Mock(return_value=html(b'<link rel="mcp" href="https://secret@example.com/mcp/">'
                                      b'<link rel="service-desc" href="/openapi.json?token=secret">'))
        report = inspect_website("https://example.com/", resolver=public_dns, fetcher=fetch)
        self.assertEqual(report["integration_candidates"], [])
        self.assertNotIn("secret", str(report))
        self.assertEqual(fetch.call_count, 1)

    def test_http_access_denied_is_reachability_not_private_access(self):
        report = inspect_website("https://example.com/", resolver=public_dns,
            fetcher=lambda *a, **k: FetchResponse(403, {"content-type": "text/html"}, b"Access denied"))
        self.assertEqual(report["http_status"], 403)
        self.assertTrue(report["reachable"])
        self.assertFalse(report["private_access"])
        self.assertFalse(report["write_ready"])

    def test_oversized_body_and_non_html(self):
        report = inspect_website("https://example.com", resolver=public_dns,
                                 fetcher=lambda *a, **k: html(b"<title>Large store</title>" + b"x" * MAX_BODY +
                                                             b'<meta name="generator" content="Shopify">'))
        self.assertIsNone(report["error"])
        self.assertTrue(report["reachable"])
        self.assertEqual(report["http_status"], 200)
        self.assertEqual(report["title"], "Large store")
        self.assertEqual(report["status"], "reachable")
        self.assertTrue(report["content_truncated"])
        self.assertEqual(report["content_sample_bytes"], MAX_BODY)
        self.assertEqual(report["platform_hints"], [])
        self.assertIn({"check": "public_content_sample", "status": "partial", "code": "body_sample_limit"}, report["checks"])
        self.assertIn("partial sample", report["next_steps"][0])
        report = inspect_website("https://example.com", resolver=public_dns,
                                 fetcher=lambda *a, **k: FetchResponse(200, {"content-type": "application/json"}, b"{}"))
        self.assertEqual(report["status"], "reachable")
        self.assertIsNone(report["title"])
        self.assertTrue(any(check["code"] == "not_html" for check in report["checks"]))

    def test_tls_and_network_error_details_are_not_exposed(self):
        for error, code in ((ssl.SSLError("secret backend TLS message"), "tls_verification_failed"),
                            (OSError("secret backend address"), "website_unreachable"),
                            (TimeoutError("secret timeout detail"), "inspection_timeout")):
            with self.subTest(code=code):
                report = inspect_website("https://example.com", resolver=public_dns, fetcher=Mock(side_effect=error))
                self.assertEqual(report["error"]["code"], code)
                self.assertNotIn("secret", str(report))

    def test_dns_deadline_bounds_the_call(self):
        release = threading.Event()
        def blocked_dns(*args, **kwargs):
            release.wait(1)
            return answers("93.184.216.34")
        try:
            with patch("gateway.websites.inspection.TOTAL_SECONDS", 0.02):
                started = time.monotonic()
                report = inspect_website("https://example.com", resolver=blocked_dns, fetcher=Mock())
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual(report["error"]["code"], "inspection_timeout")
        finally:
            release.set()

    def test_tls_connects_to_validated_ip_and_verifies_original_hostname(self):
        target = ResolvedTarget("https://example.com/", "example.com", "93.184.216.34", "/")
        context, raw = Mock(), Mock()
        with patch("gateway.websites.inspection.ssl.create_default_context", return_value=context), \
                patch("gateway.websites.inspection.socket.create_connection", return_value=raw) as connect:
            connection = PinnedHTTPSConnection(target, timeout=5, deadline=time.monotonic() + 10)
            connection.connect()
            self.assertEqual(connect.call_args.args[0], ("93.184.216.34", 443))
            context.wrap_socket.assert_called_once_with(raw, server_hostname="example.com")

    def test_all_dns_answers_checked_before_preferring_ipv4(self):
        fetch = Mock(return_value=html())
        report = inspect_website("https://example.com/",
            resolver=lambda *a, **k: answers("2606:4700::1111", "93.184.216.34"), fetcher=fetch)
        self.assertIsNone(report["error"])
        self.assertEqual(fetch.call_args.args[0].addresses, ("93.184.216.34", "2606:4700::1111"))
        fetch.reset_mock()
        report = inspect_website("https://example.com/",
            resolver=lambda *a, **k: answers("2606:4700::1111", "93.184.216.34", "10.0.0.1"), fetcher=fetch)
        self.assertEqual(report["error"]["code"], "destination_blocked")
        fetch.assert_not_called()

    def test_unreachable_ipv6_socket_falls_back_to_prevalidated_ipv4(self):
        target = ResolvedTarget("https://example.com/", "example.com", "2606:4700::1111", "/",
                                ("2606:4700::1111", "93.184.216.34"))
        context, raw = Mock(), Mock()
        with patch("gateway.websites.inspection.ssl.create_default_context", return_value=context), \
                patch("gateway.websites.inspection.socket.create_connection", side_effect=[OSError("no IPv6 route"), raw]) as connect:
            PinnedHTTPSConnection(target, timeout=5, deadline=time.monotonic()+10).connect()
            self.assertEqual([call.args[0] for call in connect.call_args_list],
                             [("2606:4700::1111", 443), ("93.184.216.34", 443)])
            context.wrap_socket.assert_called_once_with(raw, server_hostname="example.com")

    def test_tls_verification_failure_never_falls_back_to_another_ip(self):
        target = ResolvedTarget("https://example.com/", "example.com", "93.184.216.34", "/",
                                ("93.184.216.34", "2606:4700::1111"))
        context, raw = Mock(), Mock()
        context.wrap_socket.side_effect = ssl.SSLError("certificate mismatch")
        with patch("gateway.websites.inspection.ssl.create_default_context", return_value=context), \
                patch("gateway.websites.inspection.socket.create_connection", return_value=raw) as connect:
            with self.assertRaises(ssl.SSLError):
                PinnedHTTPSConnection(target, timeout=5, deadline=time.monotonic()+10).connect()
            self.assertEqual(connect.call_count, 1)
            raw.close.assert_called_once()

    def test_fetch_headers_never_include_credentials_or_cookies(self):
        target = ResolvedTarget("https://example.com/", "example.com", "93.184.216.34", "/")
        response = Mock(status=200)
        response.getheaders.return_value = [("Content-Type", "text/html")]
        response.read.return_value = b"<title>Hi</title>"
        connection = Mock()
        connection.getresponse.return_value = response
        with patch("gateway.websites.inspection.PinnedHTTPSConnection", return_value=connection):
            pinned_fetch(target, timeout=5, deadline=time.monotonic() + 10)
        headers = connection.request.call_args.kwargs["headers"]
        self.assertEqual(connection.request.call_args.args, ("GET", "/"))
        self.assertEqual(headers["Host"], "example.com")
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("Cookie", headers)
        self.assertEqual(headers["Accept-Encoding"], "identity")
        response.read.assert_called_once_with(MAX_BODY + 1)
        connection.close.assert_called_once()

    def test_fetch_reads_only_one_byte_beyond_sample_and_closes_response(self):
        response = Mock(status=200)
        response.getheaders.return_value = [("Content-Type", "text/html")]
        response.read.return_value = b"x" * (MAX_BODY + 1)
        connection = Mock()
        connection.getresponse.return_value = response
        target = ResolvedTarget("https://example.com/", "example.com", "93.184.216.34", "/")
        with patch("gateway.websites.inspection.PinnedHTTPSConnection", return_value=connection):
            result = pinned_fetch(target, timeout=5, deadline=time.monotonic()+10)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.body), MAX_BODY)
        response.read.assert_called_once_with(MAX_BODY+1)
        response.close.assert_called_once()
        connection.close.assert_called_once()

    def test_connection_close_keeps_response_reader_alive_until_body_consumed(self):
        body = b"<title>Read after connection close</title>"
        headers = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n"
        class FakeSocket:
            def __init__(self):
                self.chunks, self.closed, self.close_count = [headers, body], False, 0
            def settimeout(self, timeout):
                if self.closed:
                    raise OSError(9, "Bad file descriptor")
            def sendall(self, data):
                pass
            def recv_into(self, buffer):
                if self.closed:
                    raise OSError(9, "Bad file descriptor")
                if not self.chunks:
                    return 0
                chunk = self.chunks.pop(0)
                buffer[:len(chunk)] = chunk
                return len(chunk)
            def close(self):
                self.closed = True
                self.close_count += 1
        raw, context = FakeSocket(), Mock()
        context.wrap_socket.return_value = raw
        target = ResolvedTarget("https://example.com/", "example.com", "93.184.216.34", "/")
        with patch("gateway.websites.inspection.ssl.create_default_context", return_value=context), \
                patch("gateway.websites.inspection.socket.create_connection", return_value=raw):
            result = pinned_fetch(target, timeout=5, deadline=time.monotonic()+10)
        self.assertEqual(result.body, body)
        self.assertEqual(raw.close_count, 1)
        self.assertTrue(raw.closed)

    def test_pinned_transport_consumes_connection_close_body_from_local_fixture(self):
        body = b"<title>Pinned fixture response</title>"
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Connection", "close")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            self.skipTest("Local fixture socket is unavailable in this sandbox")
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        real_connect, context = socket.create_connection, Mock()
        context.wrap_socket.side_effect = lambda raw, **kwargs: raw
        try:
            target = ResolvedTarget("https://example.com/", "example.com", "93.184.216.34", "/")
            with patch("gateway.websites.inspection.ssl.create_default_context", return_value=context), \
                    patch("gateway.websites.inspection.socket.create_connection",
                          side_effect=lambda address, timeout: real_connect(("127.0.0.1", server.server_port), timeout=timeout)):
                result = pinned_fetch(target, timeout=5, deadline=time.monotonic()+10)
            self.assertEqual(result.body, body)
            self.assertEqual(result.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_injected_fixture_http_is_never_a_public_url_bypass(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<title>Independent fixture</title>")
            def log_message(self, *args):
                pass
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        except PermissionError:
            self.skipTest("Local fixture socket is unavailable in this sandbox")
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            def test_only_fetch(target, *, timeout, deadline):
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)
                try:
                    connection.request("GET", target.path)
                    response = connection.getresponse()
                    return FetchResponse(response.status, dict((k.lower(), v) for k,v in response.getheaders()), response.read(MAX_BODY+1))
                finally:
                    connection.close()
            result = inspect_website("https://fixture.example/", resolver=public_dns, fetcher=test_only_fetch)
            self.assertEqual(result["title"], "Independent fixture")
            self.assertFalse(result["private_access"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
