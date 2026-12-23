"""Public evidence only. Search leads and fetched sources are deliberately distinct."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Literal, Protocol
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import aiohttp
import httpx
from aiohttp.abc import AbstractResolver, ResolveResult
from pydantic import Field

from .domain import Blocked, Contract, Data, Ref, Result, Work, iso, minimize, uid, unpack
from .effects import charge
from .journal import evidence
from .providers import retry_seconds
from .queue import guard
from .store import Tx
from .tools.catalog import Catalog, Spec


class SearchProvider(Protocol):
    external: bool
    name: str

    async def search(self, query: str, recency: str | None, limit: int) -> list[Data]: ...


class Searx:
    """This service URL is fixed by the operator, never supplied by a model."""

    external = True
    name = "searxng"

    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self.transport = transport

    async def search(self, query: str, recency: str | None, limit: int) -> list[Data]:
        params = {"q": query, "format": "json", "safesearch": "1"}
        if recency:
            params["time_range"] = recency
        async with (
            httpx.AsyncClient(
                transport=self.transport, timeout=8, follow_redirects=False, trust_env=False
            ) as client,
            client.stream(
                "GET",
                self.url,
                params=params,
                headers={"accept-encoding": "identity"},
            ) as response,
        ):
            if response.status_code == 429:
                raise Blocked(
                    "search_rate_limited", retry_seconds(response.headers.get("retry-after"))
                )
            if response.status_code != 200 or "application/json" not in response.headers.get(
                "content-type", ""
            ):
                raise Blocked("search_provider_unavailable")
            data = bytearray()
            async for chunk in response.aiter_bytes(65536):
                data.extend(chunk)
                if len(data) > 1_000_000:
                    raise Blocked("search_too_large")
            rows = unpack(data.decode()).get("results")
            if not isinstance(rows, list):
                raise Blocked("invalid_search_results")
            return [r for r in rows[: limit * 4] if isinstance(r, dict)]


def public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if (
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_loopback
        or ip.is_unspecified
        or ip.is_link_local
        or "%" in address
    ):
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local:
            return False
        return ip not in ipaddress.ip_network("64:ff9b::/96") and ip not in ipaddress.ip_network(
            "64:ff9b:1::/48"
        )
    return True


def canonical(raw: str, domains: list[str] | None = None) -> str:
    try:
        if len(raw) > 1200 or re.search(r"[\x00-\x20\\<>]", raw) or minimize(raw) != raw:
            raise Blocked("unsafe_url")
        url = urlsplit(raw)
        host = (url.hostname or "").encode("idna").decode().lower().rstrip(".")
        if not host or "%" in host or url.username is not None or url.password is not None:
            raise Blocked("unsafe_authority")
        if url.scheme not in {"http", "https"} or url.port not in (
            None,
            443 if url.scheme == "https" else 80,
        ):
            raise Blocked("unsafe_scheme")
        if domains and not any(host == d or host.endswith("." + d) for d in domains):
            raise Blocked("domain_denied")
        if host in {
            "localhost",
            "discord.com",
            "discord.gg",
            "discordapp.com",
            "discordapp.net",
            "canary.discord.com",
            "ptb.discord.com",
        } or host.endswith(
            (".local", ".internal", ".localhost", ".discordapp.com", ".discordapp.net")
        ):
            raise Blocked("domain_denied")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
                raise Blocked("unsafe_host") from None
        else:
            if not public_address(str(ip)):
                raise Blocked("network_denied")
            if ip.version == 6:
                host = f"[{host}]"
        decoded = unquote(url.path + "?" + url.query)
        if re.search(
            r"(?i)(?:token|secret|key|code|sig|password|auth|cookie|session)=|\d{15,}|[\x00-\x1f\\]",
            decoded,
        ):
            raise Blocked("unsafe_url")
        return urlunsplit((url.scheme, host, url.path or "/", url.query, ""))
    except (ValueError, UnicodeError):
        raise Blocked("unsafe_url") from None


class PinnedResolver(AbstractResolver):
    def __init__(self, host: str, ips: set[str]):
        self.host = host
        self.ips = ips

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        if host.lower() != self.host:
            raise Blocked("resolver_mismatch")
        return [
            ResolveResult(
                hostname=host,
                host=ip,
                port=port,
                proto=socket.IPPROTO_TCP,
                family=socket.AF_INET6 if ":" in ip else socket.AF_INET,
                flags=socket.AI_NUMERICHOST,
            )
            for ip in sorted(self.ips)
        ]

    async def close(self) -> None:
        return None

    def create_socket(self, info: tuple[Any, ...]) -> socket.socket:
        family, kind, proto, _, addr = info
        if (
            str(ipaddress.ip_address(addr[0])) not in self.ips
            or addr[1] not in {80, 443}
            or not public_address(addr[0])
        ):
            raise Blocked("peer_denied")
        return socket.socket(family, kind, proto)


@dataclass(frozen=True, slots=True)
class Page:
    status: int
    body: bytes = b""
    mime: str = "text/plain"
    location: str = ""


class FetchProvider(Protocol):
    external: bool

    async def get(self, url: str, max_bytes: int) -> Page: ...


class PublicFetch:
    external = True

    async def get(self, url: str, max_bytes: int) -> Page:
        return await self._pinned(canonical(url), max_bytes)

    async def attachment(self, url: str, channel: str, attachment: str, limit: int) -> Page:
        target = urlsplit(url)
        prefix = f"/attachments/{channel}/{attachment}/"
        if (
            target.scheme != "https"
            or target.netloc != "cdn.discordapp.com"
            or not target.path.startswith(prefix)
            or "/" in unquote(target.path[len(prefix) :])
            or ".." in unquote(target.path)
            or "\\" in url
        ):
            raise Blocked("untrusted_attachment_origin")
        result = await self._pinned(url, limit)
        if result.status != 200:
            raise Blocked("attachment_unavailable")
        return result

    async def _pinned(self, url: str, max_bytes: int) -> Page:
        target = urlsplit(url)
        host = target.hostname
        if not host:
            raise Blocked("unsafe_host")
        port = 443 if target.scheme == "https" else 80
        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
        ips = {str(ipaddress.ip_address(str(row[-1][0]))) for row in addresses}
        if not ips or not all(map(public_address, ips)):
            raise Blocked("network_denied")
        resolver = PinnedResolver(host, ips)
        connector = aiohttp.TCPConnector(
            resolver=resolver,
            socket_factory=resolver.create_socket,
            use_dns_cache=False,
            force_close=True,
        )
        async with (
            aiohttp.ClientSession(
                connector=connector,
                timeout=aiohttp.ClientTimeout(total=8),
                trust_env=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                auto_decompress=False,
            ) as client,
            client.get(
                url, allow_redirects=False, headers={"Accept-Encoding": "identity"}
            ) as response,
        ):
            if response.status in {301, 302, 303, 307, 308}:
                return Page(response.status, location=response.headers.get("Location", ""))
            if response.status == 429:
                raise Blocked(
                    "fetch_rate_limited", retry_seconds(response.headers.get("Retry-After"))
                )
            if (
                response.status != 200
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
            ):
                raise Blocked("unavailable_response")
            if (response.content_length or 0) > max_bytes:
                raise Blocked("fetch_too_large")
            body = bytearray()
            async for chunk in response.content.iter_chunked(32768):
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise Blocked("fetch_too_large")
            return Page(200, bytes(body), response.content_type)


class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hidden = 0
        self.in_title = False
        self.title: list[str] = []
        self.body: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "template", "noscript", "svg"}:
            self.hidden += 1
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "template", "noscript", "svg"}:
            self.hidden = max(self.hidden - 1, 0)
        if tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            (self.title if self.in_title else self.body).append(data)


async def fetch_page(
    provider: FetchProvider, raw: str, limit: int, domains: list[str]
) -> tuple[str, str, str]:
    url = canonical(raw, domains)
    async with asyncio.timeout(15):
        for _ in range(5):
            response = await provider.get(url, limit)
            if response.status in {301, 302, 303, 307, 308} and response.location:
                next_url = canonical(urljoin(url, response.location), domains)
                if url.startswith("https:") and next_url.startswith("http:"):
                    raise Blocked("downgrade_denied")
                url = next_url
                continue
            if response.status != 200 or response.mime not in {
                "text/plain",
                "text/html",
                "text/markdown",
                "application/json",
            }:
                raise Blocked("unsupported_response")
            if len(response.body) > limit:
                raise Blocked("fetch_too_large")
            text = response.body.decode("utf-8-sig", errors="replace")
            title = ""
            if response.mime == "text/html":
                parser = TextExtractor()
                parser.feed(text)
                parser.close()
                text = " ".join(" ".join(parser.body).split())
                title = " ".join(parser.title)
            return url, minimize(title, 160), minimize(text, 50001)
    raise Blocked("too_many_redirects")


class Search(Contract):
    query: str = Field(min_length=2, max_length=120)
    max_results: int = Field(default=5, ge=1, le=20)
    recency: Literal["day", "month", "year"] | None = None
    domain_filters: list[str] = Field(default_factory=list, max_length=6)


class Fetch(Contract):
    url_or_result_id: str = Field(min_length=1, max_length=1200)
    max_chars: int = Field(default=2000, ge=1, le=4000)
    extract_mode: Literal["text"] = "text"


class Section(Contract):
    source_id: Ref
    offset: int = Field(default=0, ge=0, le=50000)
    query: str = Field(default="", max_length=100)
    limit: int = Field(default=1500, ge=1, le=4000)


class Cite(Contract):
    source_ids: list[Ref] = Field(min_length=1, max_length=8)


class Research:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.cfg = catalog.settings.web
        self.store = catalog.store
        self.search: SearchProvider | None = (
            Searx(self.cfg.search_url) if self.cfg.search_url else None
        )
        self.fetch: FetchProvider = PublicFetch()
        catalog.add(
            Spec(
                "web_search",
                "web",
                "Search an authorized public topic; results are unverified leads.",
                Search,
                self.find,
                "disclose",
            )
        )
        catalog.add(
            Spec(
                "web_fetch",
                "web",
                "Fetch a result ID or source URL from the public brief.",
                Fetch,
                self.read,
                "disclose",
            )
        )
        catalog.add(
            Spec(
                "web_read_section",
                "web",
                "Read a bounded cached source excerpt.",
                Section,
                self.section,
            )
        )
        catalog.add(
            Spec(
                "cite_sources",
                "web",
                "Format public source URLs, retrieval times and verification status.",
                Cite,
                self.cite,
            )
        )

    async def authorize(self, w: Work, external: bool) -> str:
        cfg = self.catalog.settings
        c = cfg.channel(w.scope)
        if (
            not self.cfg.enabled
            or w.scope.case
            or c.audience != "public"
            or not c.research
            or (external and cfg.deployment != "live")
            or w.kind in {"delegate", "council"}
        ):
            raise Blocked("research_denied")

        def check(t: Tx) -> str:
            charge(t, w, self.catalog.effects.queue)
            if not t.run(
                "UPDATE runs SET research=research+1 WHERE id=? AND research<?",
                (w.run, self.cfg.max_calls),
            ):
                raise Blocked("research_budget")
            return " ".join(
                [*self.cfg.topics, *(r["excerpt"] for r in evidence(t, w.scope, w.refs))]
            )

        return await self.store.write(check)

    def save(
        self, t: Tx, w: Work, url: str, title: str, body: str, source: str, fetched: bool
    ) -> Data:
        guard(t, w)
        view = (
            t.require(
                """INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(scope,url)
               DO UPDATE SET provider=excluded.provider,title=excluded.title,excerpt=excluded.excerpt,
               retrieved=excluded.retrieved,expires=excluded.expires,fetched=excluded.fetched,
               truncated=excluded.truncated WHERE excluded.fetched OR NOT fetched OR expires<=?
               RETURNING id,url,title,provider,retrieved,fetched,truncated""",
                (
                    uid(),
                    w.scope.key,
                    url,
                    source,
                    title,
                    body[:50000],
                    t.now,
                    t.now + self.cfg.ttl,
                    int(fetched),
                    int(len(body) > 50000),
                    t.now,
                ),
            )
            if fetched
            else self.lead(t, w, url, title, body, source)
        )
        view["fetched_at"] = iso(view.pop("retrieved"))
        return view

    def lead(self, t: Tx, w: Work, url: str, title: str, body: str, source: str) -> Data:
        t.run(
            "DELETE FROM sources WHERE scope=? AND url=? AND expires<=?", (w.scope.key, url, t.now)
        )
        t.run(
            "INSERT OR IGNORE INTO sources VALUES(?,?,?,?,?,?,?,?,0,0)",
            (uid(), w.scope.key, url, source, title, body[:400], t.now, t.now + self.cfg.ttl),
        )
        return t.require(
            "SELECT id,url,title,provider,retrieved,fetched,truncated FROM sources WHERE scope=? AND url=?",
            (w.scope.key, url),
        )

    async def find(self, w: Work, a: Data, slot: str) -> Result:
        if not self.search or not self.cfg.enabled:
            return Result("unavailable", "configure_searxng")
        brief = await self.authorize(w, self.search.external)
        q = a["query"].strip()
        if (
            not re.fullmatch(r"[\w .+\-]{2,120}", q)
            or re.search(r"\d{8,}|[A-Za-z0-9_-]{30,}", q)
            or minimize(q) != q
            or len(q.split()) > 12
            or any(term not in brief.casefold() for term in q.casefold().split())
        ):
            raise Blocked("nonpublic_query")
        limit = min(a["max_results"], self.cfg.max_results)
        provider = self.search.name
        try:
            results = await self.search.search(q, a["recency"], limit)
        except (ValueError, httpx.HTTPError, TimeoutError):
            return Result("unavailable", "search_provider_unavailable")

        def save(t: Tx) -> Result:
            seen: set[str] = set()
            rows = []
            for raw in results:
                try:
                    url = canonical(str(raw.get("url", "")), self.cfg.domains)
                    canonical(url, a["domain_filters"])
                except Blocked:
                    continue
                if url in seen:
                    continue
                seen.add(url)
                snippet = minimize(str(raw.get("content", "")), 300)
                row = self.save(
                    t, w, url, minimize(str(raw.get("title", "")), 120), snippet, provider, False
                )
                rows.append({**row, "snippet": snippet})
                if len(rows) >= limit:
                    break
            return Result("success", "search_leads", {"results": rows})

        return await self.store.write(save)

    async def source(self, w: Work, ref: str) -> Data:
        def get(t: Tx) -> Data:
            guard(t, w)
            return t.require(
                "SELECT * FROM sources WHERE scope=? AND id=? AND expires>?",
                (w.scope.key, ref, t.now),
            )

        return await self.store.read(get)

    async def read(self, w: Work, a: Data, slot: str) -> Result:
        if not self.cfg.enabled:
            return Result("unavailable", "web_disabled")
        brief = await self.authorize(w, self.fetch.external)
        ref = a["url_or_result_id"]
        if "://" in ref:
            url = canonical(ref, self.cfg.domains)
            if ref not in re.findall(r"https?://[^\s<>]+", brief):
                raise Blocked("url_not_in_public_brief")
        else:
            url = (await self.source(w, ref))["url"]
        try:
            url, title, text = await fetch_page(
                self.fetch, url, self.cfg.max_bytes, self.cfg.domains
            )
        except (OSError, TimeoutError, aiohttp.ClientError):
            return Result("unavailable", "fetch_failed")
        row = await self.store.write(lambda t: self.save(t, w, url, title, text, "fetch", True))
        length = a["max_chars"]
        return Result(
            "success",
            "untrusted_source",
            {**row, "text": text[:length], "truncated": len(text) > length},
        )

    async def section(self, w: Work, a: Data, slot: str) -> Result:
        row = await self.source(w, a["source_id"])
        if not row["fetched"]:
            raise Blocked("fetch_first")
        text = row["excerpt"]
        start = text.casefold().find(a["query"].casefold()) if a["query"] else a["offset"]
        if start < 0:
            raise Blocked("no_match")
        return Result(
            "success",
            "untrusted_source",
            {"text": text[start : start + a["limit"]], "offset": start},
        )

    async def cite(self, w: Work, a: Data, slot: str) -> Result:
        items = []
        for ref in dict.fromkeys(a["source_ids"]):
            row = await self.source(w, ref)
            status = "fetched" if row["fetched"] else "unverified lead"
            items.append(f"<{row['url']}> ({status}, {iso(row['retrieved'])})")
        return Result("success", "citations", {"text": "\n".join(items)})
