"""Public HTTPS evidence only; never authenticates or invokes discovered links."""
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
import http.client
import io
import ipaddress
import queue
import re
import socket
import ssl
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_BODY = 65_536
MAX_REDIRECTS = 3
TOTAL_SECONDS = 10
REQUEST_SECONDS = 5


class WebsiteInspectionError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class ResolvedTarget:
    url: str
    hostname: str
    ip: str
    path: str
    addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class FetchResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool = False


def normalize_url(value):
    if (not isinstance(value, str) or len(value) > 2048 or not value
            or re.search(r"[\x00-\x20\x7f]", value) or "\\" in value):
        raise WebsiteInspectionError("invalid_url", "Supply an HTTPS URL of at most 2048 characters without whitespace")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = parsed.hostname
        if (parsed.scheme != "https" or not host or port not in (None, 443)
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment):
            raise ValueError
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
        if not host or "%" in host:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
            authority = f"[{host}]" if address.version == 6 else host
        except ValueError:
            if len(host) > 253 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                      for label in host.split(".")):
                raise ValueError
            authority = host
        path = parsed.path or "/"
        return urlunsplit(("https", authority, path, "", "")), host, path
    except (ValueError, UnicodeError):
        raise WebsiteInspectionError("invalid_url", "Only public HTTPS URLs on port 443 without credentials, query, or fragment are supported") from None


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WebsiteInspectionError("inspection_timeout", "The public inspection exceeded its time budget")
    return remaining


def _resolve(host, resolver, deadline):
    # DNS has no portable stdlib deadline; a daemon isolates the caller's budget.
    output = queue.Queue(maxsize=1)
    def resolve():
        try:
            output.put((True, resolver(host, 443, type=socket.SOCK_STREAM)))
        except Exception:
            output.put((False, None))
    threading.Thread(target=resolve, daemon=True).start()
    try:
        success, records = output.get(timeout=_remaining(deadline))
    except queue.Empty:
        raise WebsiteInspectionError("inspection_timeout", "DNS lookup exceeded the inspection time budget") from None
    if not success or not records:
        raise WebsiteInspectionError("dns_unavailable", "The public hostname could not be resolved")
    addresses = []
    for record in records:
        try:
            address = ipaddress.ip_address(record[4][0])
        except (ValueError, IndexError, TypeError):
            raise WebsiteInspectionError("destination_blocked", "The hostname returned an unsupported address") from None
        mapped = getattr(address, "ipv4_mapped", None)
        if (not address.is_global or address.is_multicast or address.is_unspecified
                or (mapped is not None and not mapped.is_global)):
            raise WebsiteInspectionError("destination_blocked", "All destination addresses must be public internet addresses")
        addresses.append(str(address))
    # Prefer IPv4 on hosts without IPv6 routing; every answer was validated above.
    return tuple(sorted(set(addresses), key=lambda value: ipaddress.ip_address(value).version))


class _DeadlineRaw(io.RawIOBase):
    def __init__(self, sock, deadline, release):
        self.sock, self.deadline, self.release = sock, deadline, release

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(min(REQUEST_SECONDS, _remaining(self.deadline)))
        return self.sock.recv_into(buffer)

    def close(self):
        if not self.closed:
            try:
                super().close()
            finally:
                self.release()


class _DeadlineSocket:
    def __init__(self, sock, deadline):
        self.sock, self.deadline = sock, deadline
        self.readers, self.closing, self.socket_closed = 0, False, False

    def makefile(self, mode, *args, **kwargs):
        if mode != "rb":
            raise ValueError("Only binary response reading is supported")
        if self.closing:
            raise OSError("Socket is closed")
        self.readers += 1
        return io.BufferedReader(_DeadlineRaw(self.sock, self.deadline, self._release))

    def _release(self):
        self.readers -= 1
        self._close_if_unused()

    def _close_if_unused(self):
        if self.closing and self.readers == 0 and not self.socket_closed:
            self.socket_closed = True
            self.sock.close()

    def close(self):
        # Like socket.makefile(), the response reader retains the descriptor after
        # HTTPConnection closes a Connection: close socket before body consumption.
        self.closing = True
        self._close_if_unused()

    def sendall(self, data):
        self.sock.settimeout(min(REQUEST_SECONDS, _remaining(self.deadline)))
        return self.sock.sendall(data)

    def __getattr__(self, name):
        return getattr(self.sock, name)


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, target, *, timeout, deadline):
        super().__init__(target.hostname, port=443, timeout=timeout, context=ssl.create_default_context())
        self.target, self.deadline = target, deadline

    def connect(self):
        # No second hostname resolution, proxy environment, or unchecked TLS destination.
        addresses = self.target.addresses or (self.target.ip,)
        for index, address in enumerate(addresses):
            try:
                raw = socket.create_connection((address, 443), timeout=min(self.timeout, _remaining(self.deadline)))
            except OSError:
                # Only a failed socket connection may try another prevalidated IP.
                if index == len(addresses) - 1:
                    raise
                continue
            try:
                raw.settimeout(min(self.timeout, _remaining(self.deadline)))
                secured = self._context.wrap_socket(raw, server_hostname=self.target.hostname)
            except BaseException:
                raw.close()
                raise
            self.sock = _DeadlineSocket(secured, self.deadline)
            return


def pinned_fetch(target, *, timeout, deadline):
    connection = PinnedHTTPSConnection(target, timeout=timeout, deadline=deadline)
    response = None
    try:
        connection.request("GET", target.path, headers={
            "Host": f"[{target.hostname}]" if ":" in target.hostname else target.hostname,
            "User-Agent": "AFI-Public-Inspector/0.1",
            "Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.1",
            "Accept-Encoding": "identity",
            "Connection": "close",
        })
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        # Redirect bodies are never downloaded; only the next bounded URL is inspected.
        if response.status in (301, 302, 303, 307, 308):
            return FetchResponse(response.status, headers, b"")
        if headers.get("content-encoding", "identity").lower() not in ("", "identity"):
            raise WebsiteInspectionError("unsupported_encoding", "The website ignored the uncompressed response request")
        body = response.read(MAX_BODY + 1)
        return FetchResponse(response.status, headers, body[:MAX_BODY], truncated=len(body) > MAX_BODY)
    finally:
        if response is not None:
            response.close()
        connection.close()


class _PageEvidence(HTMLParser):
    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.url, self.title_parts, self.description = url, [], None
        self.in_title, self.hints, self.descriptors = False, [], []

    def hint(self, platform, evidence):
        if not any(item["platform"] == platform for item in self.hints):
            self.hints.append({"platform": platform, "confidence": "hint_only", "evidence": evidence})

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        if tag == "title":
            self.in_title = True
        if tag == "meta":
            name, content = attrs.get("name", "").lower(), attrs.get("content", "")
            if name == "description" and self.description is None:
                self.description = content[:300]
            if name == "generator":
                for name, marker in (("shopify", "shopify"), ("woocommerce", "woocommerce"), ("wordpress", "wordpress")):
                    if marker in content.lower():
                        self.hint(name, "Public generator metadata names " + name)
        if "data-wf-site" in attrs:
            self.hint("webflow", "Public page contains a Webflow site attribute")
        if tag == "script":
            host = urlsplit(urljoin(self.url, attrs.get("src", ""))).hostname or ""
            if host == "cdn.shopify.com":
                self.hint("shopify", "Public script refers to cdn.shopify.com")
        if tag == "link" and len(self.descriptors) < 10:
            rel = attrs.get("rel", "").lower().split()
            kind = attrs.get("type", "").lower()
            descriptor = ("mcp" if "mcp" in rel else "openapi" if
                          ("service-desc" in rel or "openapi" in kind) else None)
            if descriptor and attrs.get("href"):
                try:
                    url, _, _ = normalize_url(urljoin(self.url, attrs["href"]))
                except WebsiteInspectionError:
                    return
                self.descriptors.append({"kind": descriptor, "url": url, "status": "declared_unverified",
                                         "fetched": False, "evidence": "Public link metadata"})

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)


def inspect_website(url, *, resolver=socket.getaddrinfo, fetcher=pinned_fetch):
    """Return bounded public evidence. Injectable transports are Python test seams only."""
    started = time.monotonic()
    deadline = started + TOTAL_SECONDS
    report = {
        "status": "unreachable", "normalized_url": None, "origin": None,
        "inspected_at": datetime.now(timezone.utc).isoformat(),
        "public_inspection_only": True, "private_access": False, "write_ready": False,
        "reachable": False, "http_status": None, "content_truncated": False,
        "content_sample_bytes": 0, "checks": [], "platform_hints": [],
        "integration_candidates": [], "title": None, "description": None,
        "redirect_count": 0, "error": None,
        "next_steps": ["Public inspection does not verify website ownership or private API access",
                       "Select a supported integration and authorize an account to test private capabilities"],
    }
    try:
        current, _, _ = normalize_url(url)
        report["normalized_url"] = current
        seen = set()
        for hop in range(MAX_REDIRECTS + 1):
            current, host, path = normalize_url(current)
            if current in seen:
                raise WebsiteInspectionError("redirect_loop", "The public website redirects in a loop")
            seen.add(current)
            addresses = _resolve(host, resolver, deadline)
            target = ResolvedTarget(current, host, addresses[0], path, addresses)
            request_deadline = min(deadline, time.monotonic() + REQUEST_SECONDS)
            response = fetcher(target, timeout=min(REQUEST_SECONDS, _remaining(deadline)), deadline=request_deadline)
            _remaining(deadline)
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise WebsiteInspectionError("invalid_redirect", "The website returned a redirect without a destination")
                if hop == MAX_REDIRECTS:
                    raise WebsiteInspectionError("too_many_redirects", "The website exceeded the three-redirect inspection limit")
                current = urljoin(current, location)
                report["redirect_count"] += 1
                continue
            body = response.body[:MAX_BODY]
            truncated = response.truncated or len(response.body) > MAX_BODY
            report.update(normalized_url=current, origin=f"https://{urlsplit(current).netloc}",
                          reachable=True, http_status=response.status, status="reachable",
                          content_truncated=truncated, content_sample_bytes=len(body))
            report["checks"].append({"check": "public_https", "status": "passed", "code": "response_received"})
            report["checks"].append({"check": "public_content_sample", "status": "partial" if truncated else "passed",
                                     "code": "body_sample_limit" if truncated else "body_within_limit"})
            if truncated:
                report["next_steps"].insert(0, "Only the first 64 KiB of the response was inspected; missing hints may exist beyond this partial sample")
            content_type = response.headers.get("content-type", "").lower()
            if "text/html" in content_type or "application/xhtml+xml" in content_type:
                page = _PageEvidence(current)
                page.feed(body.decode("utf-8", errors="replace"))
                report.update(title=" ".join("".join(page.title_parts).split())[:200] or None,
                              description=page.description, platform_hints=page.hints,
                              integration_candidates=page.descriptors)
                if page.hints or page.descriptors:
                    report["status"] = "integration_candidate"
            else:
                report["checks"].append({"check": "html_metadata", "status": "skipped", "code": "not_html"})
            if not 200 <= response.status < 300:
                report["next_steps"].insert(0, "The website responded with an HTTP error; no authentication or bypass was attempted")
            break
    except WebsiteInspectionError as exc:
        report["status"] = "blocked_destination" if exc.code in ("invalid_url", "destination_blocked") else "unreachable"
        report["error"] = {"code": exc.code, "message": exc.message}
    except (TimeoutError, socket.timeout):
        report["error"] = {"code": "inspection_timeout", "message": "The public website did not respond within the inspection budget"}
    except ssl.SSLError:
        report["error"] = {"code": "tls_verification_failed", "message": "The website's TLS connection could not be verified"}
    except (OSError, http.client.HTTPException, ValueError):
        report["error"] = {"code": "website_unreachable", "message": "The public website response could not be inspected"}
    if report["error"]:
        report["checks"].append({"check": "public_https", "status": "failed", "code": report["error"]["code"]})
    report["checks"].extend([
        {"check": "private_account_access", "status": "not_tested", "code": "authorization_required"},
        {"check": "action_execution", "status": "not_tested", "code": "integration_required"},
    ])
    report["duration_ms"] = round((time.monotonic() - started) * 1000)
    return report
