"""Bounded discovery of inert, same-origin content links; never a recursive crawl."""
from functools import partial
from html.parser import HTMLParser
import re
import time
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

from gateway.websites import inspection

MAX_DISCOVERY_BYTES = 1_048_576
_SKIP = re.compile(r"(?:login|log-in|logout|sign.?in|sign.?up|checkout|cart|account|admin|delete|unsubscribe|download|billing)", re.I)
_PREFERRED = ("about", "privacy", "legal", "terms", "contact", "help", "security", "newsroom")


class ContentLinks(HTMLParser):
    def __init__(self, url, origin, policy):
        super().__init__(convert_charrefs=True)
        self.url, self.origin, self.policy = url, origin, policy
        self.links = set()
        self.base_url, self.base_seen = url, False

    def handle_starttag(self, tag, attrs):
        if tag == "base" and not self.base_seen and dict(attrs).get("href") is not None:
            self.base_seen = True
            try:
                self.base_url = urljoin(self.url, dict(attrs)["href"])
            except ValueError:
                pass
            return
        if tag != "a" or len(self.links) >= 128:
            return
        href = dict(attrs).get("href")
        if not href:
            return
        try:
            value = urldefrag(urljoin(self.base_url, href))[0]
            destination = inspection.parse_destination(value, self.policy)
        except (ValueError, inspection.WebsiteInspectionError):
            return
        path = unquote(urlsplit(destination.url).path).lower()
        if (inspection.origin_of(destination.url) != self.origin or destination.url == self.url
                or _SKIP.search(path) or re.search(r"\.(?:js|css|png|jpg|jpeg|svg|pdf|zip|xml|json|mp4|woff2?)$", path)):
            return
        self.links.add(destination.url)

    def candidates(self):
        def rank(url):
            path = urlsplit(url).path.lower()
            return (next((i for i, word in enumerate(_PREFERRED) if word in path), len(_PREFERRED)), len(path), url)
        return sorted(self.links, key=rank)[:8]


def discover(url, origin, *, policy, resolver, fetcher):
    destination, response = inspection._follow(
        url, policy=policy, resolver=resolver,
        fetcher=partial(fetcher, accept=inspection.HTML_ACCEPT, max_body=MAX_DISCOVERY_BYTES),
        deadline=time.monotonic() + inspection.TOTAL_SECONDS,
    )
    if inspection.origin_of(destination.url) != origin:
        raise inspection.WebsiteInspectionError("redirected_off_website", "Inspect the final website origin first")
    if not 200 <= response.status < 300:
        raise inspection.WebsiteInspectionError("page_http_error", f"The page returned HTTP {response.status}")
    if "html" not in response.headers.get("content-type", "").lower():
        raise inspection.WebsiteInspectionError("unsupported_content_type", "Link discovery requires an HTML page")
    body = response.body[:MAX_DISCOVERY_BYTES]
    parser = ContentLinks(destination.url, origin, policy)
    parser.feed(body.decode("utf-8", errors="replace"))
    return {"url": destination.url, "candidates": parser.candidates(), "sampled_bytes": len(body),
            "sample_truncated": response.truncated or len(response.body) > MAX_DISCOVERY_BYTES, "error": None}
