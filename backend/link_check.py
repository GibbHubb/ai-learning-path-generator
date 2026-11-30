"""AP50 — check the resource links the model suggests, without trusting them.

Enrichment asks the model for "real, publicly accessible" resources, but a model can
name a page that never existed. This module asks each URL's server whether it is
there, and labels the link; it never drops one.

Three labels (plus one for links stored before AP50):

    verified    the final hop answered 2xx or 3xx
    unverified  exists-or-unknown: 401/403/405/429, any 5xx, a timeout, a TLS
                error, a URL the SSRF guard refused. Many real sites refuse a
                request from a datacentre IP, so "blocked" must not read as "dead".
    dead        the host does not resolve, the connection is refused, or the
                server says 404 / 410
    unchecked   (never written here) a resource stored before link checking existed

Costs are bounded on purpose (enrichment runs inside a serverless function):
    * each URL gets PER_URL_TIMEOUT seconds in total, at most MAX_REDIRECTS hops,
      on port 80 or 443 only;
    * one milestone's links are checked concurrently under DEADLINE seconds;
    * no response body is read: HEAD first, and when HEAD is refused a streamed
      GET whose body is never iterated (closed as soon as the headers arrive).
    * zero model calls.

SSRF: the URLs are model-chosen, and the server now fetches them. Every hop,
including each redirect target, must be http(s) and its host must resolve ONLY to
global (public) addresses, otherwise the hop is not requested and the link is
`unverified`. Residual risk, accepted: httpx resolves the host again when it
connects, so a DNS answer that changes between the two lookups (rebinding) is not
caught. The blast radius is a HEAD/GET whose response body is never read and whose
status collapses to one of three labels.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import ipaddress
import json
import logging
import re
import socket
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import httpx

logger = logging.getLogger(__name__)

VERIFIED = "verified"
UNVERIFIED = "unverified"
DEAD = "dead"
UNCHECKED = "unchecked"
STATUSES = (VERIFIED, UNVERIFIED, DEAD, UNCHECKED)

# Enrichment runs milestone by milestone in a BackgroundTask after the response, in
# the same Vercel function invocation, so these bound the tail: 8 milestones add
# at most 32 s of link checks (review, 2026-11-30: was 5 s / 8 s).
PER_URL_TIMEOUT = 4.0   # seconds, the whole URL: every hop and both methods
DEADLINE = 4.0          # seconds, all of one milestone's links together
MAX_REDIRECTS = 3

DEAD_CODES = {404, 410}
# HEAD is refused or mis-answered by enough servers that one of these on a HEAD is
# not believed: the same hop is asked again with a GET (body never read).
GET_FALLBACK_CODES = {403, 404, 405, 501}

USER_AGENT = ("Mozilla/5.0 (compatible; ai-path-link-check/1.0; "
              "+https://ai-path-blush.vercel.app)")


class Refused(Exception):
    """The SSRF guard would not let this hop be requested."""


class HostNotFound(Exception):
    """DNS has no answer for the host: the link points nowhere."""


# ── SSRF guard ──────────────────────────────────────────────────────────────

def _system_resolve(host: str) -> list[str]:
    """Every address `host` resolves to, from the system resolver."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise HostNotFound(host) from e
    return sorted({info[4][0] for info in infos})


_resolve = _system_resolve  # tests replace this: no real DNS in CI


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _is_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    # IPv4-mapped IPv6 (::ffff:127.0.0.1) is judged by the IPv4 address inside it.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    # NAT64 (64:ff9b::/96) wraps an IPv4 address that a NAT64 gateway would reach;
    # Python calls the prefix global, so refuse it outright (review, 2026-11-30).
    if isinstance(addr, ipaddress.IPv6Address) and addr in _NAT64:
        return False
    return addr.is_global and not addr.is_multicast


def guard(url: str) -> None:
    """Raise Refused unless `url` is http(s) on a host that resolves only to public
    addresses; raise HostNotFound when the host does not resolve at all."""
    try:
        parts = urlsplit(url)
    except ValueError as e:
        raise Refused(f"unparseable URL: {e}") from e
    if parts.scheme not in ("http", "https"):
        raise Refused(f"scheme {parts.scheme!r} is not http(s)")
    host = parts.hostname
    if not host:
        raise Refused("no host")
    try:
        port = parts.port
    except ValueError as e:
        raise Refused(f"bad port: {e}") from e
    if port not in (None, 80, 443):
        # Real learning resources live on the default ports; anything else is the
        # shape of an internal-service probe (review, 2026-11-30).
        raise Refused(f"port {port} is not 80 or 443")
    # httpx connects using its OWN parser. If it reads a different host out of a
    # tricky authority (backslashes, stacked '@', control characters), the host
    # judged here is not the host contacted: refuse rather than guess (review).
    if "\\" in url or any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise Refused("backslash or control character in URL")
    try:
        if httpx.URL(url).host.lower().rstrip(".") != host.lower().rstrip("."):
            raise Refused("URL parsers disagree on the host")
    except httpx.InvalidURL as e:
        raise Refused(f"httpx cannot parse the URL: {e}") from e
    try:
        ipaddress.ip_address(host)
        addresses = [host]  # a literal IP: nothing to resolve
    except ValueError:
        addresses = _resolve(host)
    if not addresses:
        raise HostNotFound(host)
    bad = [a for a in addresses if not _is_public(a)]
    if bad:
        raise Refused(f"{host} resolves to a non-public address")


# Bounded: if 8 lookups are stuck at once, later ones queue and their links come
# back `unverified` at the deadline. Degrades, never raises.
_DNS_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="link-dns")


# ── one URL ─────────────────────────────────────────────────────────────────

def _classify_code(code: int) -> str:
    if 200 <= code < 400:
        return VERIFIED
    if code in DEAD_CODES:
        return DEAD
    # 401/403/405/429, 5xx and anything unusual: the server exists, the page may.
    return UNVERIFIED


async def _request_headers_only(client: httpx.AsyncClient, method: str, url: str) -> httpx.Response:
    """Send one request and return as soon as the status line and headers arrive.
    The body is never read: the stream is closed before returning."""
    req = client.build_request(method, url)
    resp = await client.send(req, stream=True, follow_redirects=False)
    await resp.aclose()
    return resp


async def _check_one(client: httpx.AsyncClient, url: str) -> str:
    current = url
    for _hop in range(MAX_REDIRECTS + 1):
        try:
            # On a pool of our own, not asyncio's default executor: asyncio.run() joins
            # the default executor before it returns, so a resolver that never answers
            # would hold the caller past DEADLINE (code review, 2026-11-25). A stuck
            # lookup here only occupies one of these threads until the OS gives up.
            await asyncio.get_running_loop().run_in_executor(_DNS_POOL, guard, current)
        except HostNotFound:
            return DEAD
        except Refused as e:
            logger.info("link_check: refused %s (%s)", current, e)
            return UNVERIFIED

        resp = await _request_headers_only(client, "HEAD", current)
        if resp.status_code in GET_FALLBACK_CODES:
            resp = await _request_headers_only(client, "GET", current)

        location = resp.headers.get("location")
        if resp.is_redirect and location:
            current = urljoin(current, location)
            continue
        return _classify_code(resp.status_code)
    # Still redirecting after MAX_REDIRECTS hops: not followed, not judged.
    return UNVERIFIED


async def check_url(client: httpx.AsyncClient, url: str) -> str:
    """One URL's label. Never raises; anything unexpected is `unverified`."""
    try:
        return await asyncio.wait_for(_check_one(client, url), timeout=PER_URL_TIMEOUT)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return UNVERIFIED
    except httpx.ConnectError as e:
        # DNS was already answered by guard(), so a connect failure here is either a
        # refusal (nothing listens there: dead) or TLS and the like (unknown).
        refused = isinstance(e.__cause__, ConnectionRefusedError) or "refused" in str(e).lower()
        return DEAD if refused else UNVERIFIED
    except Exception as e:  # noqa: BLE001  a checker bug must never fail enrichment
        logger.info("link_check: %s on %s: %s", type(e).__name__, url, e)
        return UNVERIFIED


# ── many URLs ───────────────────────────────────────────────────────────────

def _client_kwargs() -> dict:
    return {
        "timeout": httpx.Timeout(PER_URL_TIMEOUT),
        "headers": {"User-Agent": USER_AGENT, "Accept": "*/*"},
        "follow_redirects": False,  # every hop goes back through guard()
        # No proxy from the environment: with HTTP(S)_PROXY set, the connect target
        # would be the proxy, not the host guard() judged.
        "trust_env": False,
    }


def _make_client() -> httpx.AsyncClient:
    """The HTTP client. Tests replace this with one on an httpx.MockTransport."""
    return httpx.AsyncClient(**_client_kwargs())


async def check_urls(urls, deadline: float | None = DEADLINE, concurrency: int = 16) -> dict[str, str]:
    """{url: label} for every distinct URL. Any URL still pending at `deadline`
    seconds is `unverified`; the call itself returns within the deadline."""
    unique = list(dict.fromkeys(u for u in urls if isinstance(u, str)))
    if not unique:
        return {}
    results = {u: UNVERIFIED for u in unique}
    sem = asyncio.Semaphore(concurrency)

    async with _make_client() as client:
        async def run(u):
            async with sem:
                results[u] = await check_url(client, u)

        tasks = [asyncio.create_task(run(u)) for u in unique]
        _done, pending = await asyncio.wait(tasks, timeout=deadline)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    return results


def check_urls_sync(urls, deadline: float | None = DEADLINE, concurrency: int = 16) -> dict[str, str]:
    """check_urls from synchronous code (enrichment runs in a BackgroundTask thread).
    If this thread already runs an event loop, the check runs on a fresh thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(check_urls(urls, deadline, concurrency))
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, check_urls(urls, deadline, concurrency)).result()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


_HTTP_URL = re.compile(r"^https?://", re.I)


def annotate_resources(resources: list) -> list:
    """Return `resources` with `link_status` and `checked_at` on every dict resource.

    A failure inside the checker labels every link `unverified`; it never raises,
    so the enrichment it decorates is never lost. A dict with no usable URL is
    `unverified` (nothing to check), and a non-http(s) URL (javascript:, data:, ...)
    is `dead` without a request. Plain-string resources (the pre-enrichment
    shape) carry no URL and are returned unchanged.
    """
    urls = [r.get("url") for r in resources if isinstance(r, dict)]
    try:
        labels = check_urls_sync([u for u in urls if isinstance(u, str) and _HTTP_URL.match(u)])
    except Exception:  # noqa: BLE001
        logger.warning("link_check: checker failed; every link marked unverified", exc_info=True)
        labels = {}
    stamp = now_iso()
    out = []
    for r in resources:
        if isinstance(r, dict):
            url = r.get("url")
            if isinstance(url, str) and url and not _HTTP_URL.match(url):
                # javascript:, data:, ftp:, a bare path: never a usable link for a
                # learner, so "dead", and the UI never makes it clickable.
                label = DEAD
            elif isinstance(url, str):
                label = labels.get(url, UNVERIFIED)
            else:
                label = UNVERIFIED
            r = {**r, "link_status": label, "checked_at": stamp}
        out.append(r)
    return out


# ── aggregates over stored milestones ───────────────────────────────────────

def stored_resources(raw: str | None) -> list:
    """The resources column parsed; anything unparseable is no resources."""
    try:
        parsed = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def stored_link_counts(raw_columns) -> dict:
    """Count link labels across an iterable of `milestones.resources` values.

    Only dict resources with a URL are links; plain strings (the pre-enrichment
    shape) are not counted. A link with no or an unknown `link_status` was stored
    before AP50 and counts as `unchecked`.
    """
    counts = {s: 0 for s in STATUSES}
    for raw in raw_columns:
        for r in stored_resources(raw):
            if not (isinstance(r, dict) and r.get("url")):
                continue
            status = r.get("link_status")
            counts[status if status in STATUSES else UNCHECKED] += 1
    counts["total"] = sum(counts[s] for s in STATUSES)
    return counts
