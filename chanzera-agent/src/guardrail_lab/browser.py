from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/159.0.0.0 Safari/537.36"
)
MAX_PAGE_BYTES = 3_000_000
MAX_PAGE_TEXT = 30_000


class _BingResults(HTMLParser):
    """Extract conventional Bing organic-result blocks without external packages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self.current: dict[str, str] | None = None
        self.depth = 0
        self.in_heading = False
        self.in_anchor = False
        self.in_snippet = False
        self.anchor_parts: list[str] = []
        self.snippet_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        classes = (attrs_dict.get("class") or "").split()
        if tag == "li" and "b_algo" in classes:
            self.current = {"title": "", "url": "", "snippet": ""}
            self.depth = 1
            return
        if self.current is None:
            return
        self.depth += 1
        if tag == "h2":
            self.in_heading = True
        elif tag == "a" and self.in_heading and not self.current["url"]:
            self.current["url"] = attrs_dict.get("href") or ""
            self.in_anchor = True
            self.anchor_parts = []
        elif tag == "p" and not self.current["snippet"]:
            self.in_snippet = True
            self.snippet_parts = []

    def handle_data(self, data: str) -> None:
        if self.current is None:
            return
        if self.in_anchor:
            self.anchor_parts.append(data)
        if self.in_snippet:
            self.snippet_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.current is None:
            return
        if tag == "a" and self.in_anchor:
            self.current["title"] = " ".join(" ".join(self.anchor_parts).split())
            self.in_anchor = False
        elif tag == "h2":
            self.in_heading = False
        elif tag == "p" and self.in_snippet:
            self.current["snippet"] = " ".join(" ".join(self.snippet_parts).split())
            self.in_snippet = False
        self.depth -= 1
        if tag == "li" and self.depth <= 0:
            if self.current.get("title") and self.current.get("url", "").startswith("http"):
                self.results.append(self.current)
            self.current = None
            self.depth = 0
            self.in_heading = self.in_anchor = self.in_snippet = False


class _BraveResults(HTMLParser):
    """Extract Brave Search organic-result blocks without external packages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self.current: dict[str, str] | None = None
        self.depth = 0
        self.in_anchor = False
        self.in_title = False
        self.title_depth = 0
        self.in_snippet = False
        self.snippet_depth = 0
        self.title_parts: list[str] = []
        self.snippet_parts: list[str] = []
        self.seen_urls: set[str] = set()

    def _finish_current(self) -> None:
        if self.current is None:
            return
        url = (self.current.get("url") or "").strip()
        title = " ".join(" ".join(self.title_parts).split())
        snippet = " ".join(" ".join(self.snippet_parts).split())
        if url.startswith(("http://", "https://")) and title and url not in self.seen_urls:
            self.seen_urls.add(url)
            self.results.append({"title": title, "url": url, "snippet": snippet})
        self.current = None
        self.depth = 0
        self.in_anchor = False
        self.in_title = False
        self.title_depth = 0
        self.in_snippet = False
        self.snippet_depth = 0
        self.title_parts = []
        self.snippet_parts = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        classes = set((attrs_dict.get("class") or "").split())
        data_type = (attrs_dict.get("data-type") or "").lower()
        is_result_card = (
            tag == "div"
            and (data_type == "web" or ("snippet" in classes and "standalone" not in classes))
        )
        if is_result_card and self.current is None:
            self.current = {"title": "", "url": "", "snippet": ""}
            self.depth = 1
            return
        if self.current is None:
            return
        self.depth += 1
        if self.in_title:
            self.title_depth += 1
        if self.in_snippet:
            self.snippet_depth += 1

        if tag == "a" and not self.current["url"]:
            href = (attrs_dict.get("href") or "").strip()
            if href.startswith(("http://", "https://")):
                self.current["url"] = href
                self.in_anchor = True

        if not self.in_title and (
            "title" in classes
            or "heading-serpresult" in classes
            or "search-result-title" in classes
        ):
            self.in_title = True
            self.title_depth = 1
            self.title_parts = []
        elif not self.in_snippet and (
            "snippet-description" in classes
            or "generic-snippet" in classes
            or "content" in classes
            or "description" in classes
        ):
            self.in_snippet = True
            self.snippet_depth = 1
            self.snippet_parts = []

    def handle_data(self, data: str) -> None:
        if self.current is None:
            return
        if self.in_title:
            self.title_parts.append(data)
        elif self.in_anchor and not self.title_parts:
            stripped = data.strip()
            if stripped:
                self.title_parts.append(stripped)
        if self.in_snippet:
            self.snippet_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.current is None:
            return
        if tag == "a" and self.in_anchor:
            self.in_anchor = False
        if self.in_title:
            self.title_depth -= 1
            if self.title_depth <= 0:
                self.in_title = False
                self.title_depth = 0
        if self.in_snippet:
            self.snippet_depth -= 1
            if self.snippet_depth <= 0:
                self.in_snippet = False
                self.snippet_depth = 0
        self.depth -= 1
        if self.depth <= 0:
            self._finish_current()


class _PageText(HTMLParser):
    SKIP_TAGS = {
        "script", "style", "noscript", "svg", "canvas", "nav", "footer",
        "header", "aside", "form", "button", "template",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.title_depth = 0
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[dict[str, str]] = []
        self.active_link: dict[str, str] | None = None
        self.link_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
        if tag == "title":
            self.title_depth += 1
        if self.skip_depth == 0 and tag == "a":
            href = attrs_dict.get("href") or ""
            if href:
                self.active_link = {"url": href, "text": ""}
                self.link_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self.title_depth:
            self.title_depth -= 1
        if tag == "a" and self.active_link is not None:
            self.active_link["text"] = " ".join(" ".join(self.link_parts).split())
            if self.active_link["text"] and len(self.links) < 80:
                self.links.append(self.active_link)
            self.active_link = None
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
        if self.skip_depth == 0 and tag in {
            "p", "div", "main", "section", "article", "li", "h1", "h2",
            "h3", "h4", "br", "tr",
        }:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.title_depth:
            self.title_parts.append(data)
        if self.active_link is not None:
            self.link_parts.append(data)
        if not self.skip_depth:
            clean = " ".join(data.split())
            if clean:
                self.text_parts.append(clean + " ")


def _validate_public_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only absolute HTTP or HTTPS URLs are supported.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing embedded credentials are not supported.")
    host = parsed.hostname.lower()
    if host in ("localhost", "localhost.localdomain"):
        raise ValueError("Localhost URLs are not fetched through the web reader.")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))}
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise ValueError("Private and local network addresses are not fetched through the web reader.")
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve host: {host}") from exc
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))


def _http_get(url: str, timeout: int = 25) -> tuple[bytes, str, str]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/json,text/plain;q=0.9,*/*;q=0.7",
            "Accept-Language": "en-US,en;q=0.8",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content_type = response.headers.get("Content-Type", "")
        final_url = response.geturl()
        data = response.read(MAX_PAGE_BYTES + 1)
    if len(data) > MAX_PAGE_BYTES:
        raise ValueError("The page exceeds the 3 MB read limit.")
    return data, content_type, final_url


def _unwrap_bing_url(url: str) -> str:
    """Decode Bing's click-tracking URL into the original destination."""
    try:
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        encoded = (query.get("u") or [""])[0]
        if encoded.startswith("a1"):
            raw = encoded[2:]
            raw += "=" * (-len(raw) % 4)
            decoded = base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8", errors="replace")
            if decoded.startswith(("http://", "https://")):
                return decoded
    except Exception:
        pass
    return url


def search_web(query: str, *, limit: int = 8, engine: str = "bing") -> dict[str, Any]:
    query = " ".join((query or "").split())
    if not query:
        raise ValueError("Enter a search query.")
    if len(query) > 500:
        raise ValueError("Search query is too long.")
    limit = max(1, min(int(limit), 12))
    engines = [engine] if engine in ("bing", "brave") else ["bing", "brave"]
    errors: list[str] = []

    for provider in engines:
        if provider == "bing":
            url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": query, "count": limit})
        else:
            url = "https://search.brave.com/search?" + urllib.parse.urlencode({"q": query, "source": "web"})
        try:
            html, _, final_url = _http_get(url, timeout=25)
            parser = _BingResults() if provider == "bing" else _BraveResults()
            parser.feed(html.decode("utf-8", errors="replace"))
            results = parser.results[:limit]
            if provider == "bing":
                for item in results:
                    item["url"] = _unwrap_bing_url(item["url"])
            if results:
                return {
                    "query": query,
                    "engine": provider,
                    "results": results,
                    "count": len(results),
                    "source_url": final_url,
                }
            errors.append(f"{provider}: no organic results could be parsed")
        except Exception as exc:
            errors.append(f"{provider}: {str(exc)[:220]}")

    raise RuntimeError("Search failed. " + "; ".join(errors))


def read_web_page(url: str) -> dict[str, Any]:
    safe_url = _validate_public_url(url)
    data, content_type, final_url = _http_get(safe_url, timeout=35)
    if "html" not in content_type.lower() and "xml" not in content_type.lower():
        text = data.decode("utf-8", errors="replace")
        return {
            "url": final_url,
            "title": final_url,
            "content_type": content_type,
            "text": text[:MAX_PAGE_TEXT],
            "links": [],
        }

    parser = _PageText()
    parser.feed(data.decode("utf-8", errors="replace"))
    title = " ".join(" ".join(parser.title_parts).split()) or final_url
    text = " ".join(parser.text_parts)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    for link in parser.links:
        link["url"] = urllib.parse.urljoin(final_url, link["url"])
    return {
        "url": final_url,
        "title": title,
        "content_type": content_type,
        "text": text[:MAX_PAGE_TEXT],
        "links": parser.links[:60],
    }


def open_in_chrome(url: str) -> dict[str, str]:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only HTTP or HTTPS web addresses can be opened.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing embedded credentials are not supported.")
    chrome = os.environ.get(
        "LOCAL_LLM_CHROME",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    )
    if not os.path.isfile(chrome):
        raise FileNotFoundError(f"Google Chrome was not found at {chrome}")
    # Running Chrome with the same default profile routes this URL to the existing
    # Chrome process/session; no alternate profile or separate browser is created.
    subprocess.Popen(
        [chrome, url.strip()],
        close_fds=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {"status": "opened", "url": url.strip(), "browser": "existing Google Chrome profile"}
