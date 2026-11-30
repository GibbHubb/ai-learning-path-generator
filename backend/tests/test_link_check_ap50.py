"""AP50 — server-side checks of the resource links the model suggests.

No network anywhere: DNS is `link_check._resolve` (replaced per test) and HTTP is an
httpx.MockTransport. Covers every label, the SSRF guard (including a redirect into a
private network), the per-milestone deadline against a hanging server, enrichment
wiring (labels stored, a checker crash keeps the enrichment, zero extra model
calls) and the `links` block on GET /api/admin/usage.
"""
import asyncio
import json
import time

import httpx
import pytest

import link_check
from link_check import DEAD, UNCHECKED, UNVERIFIED, VERIFIED

PUBLIC = "93.184.215.14"


# ── helpers ─────────────────────────────────────────────────────────────────

class Server:
    """A scripted HTTP world. `routes` maps a full URL to a status code, a
    (status, headers) pair, an Exception to raise, or a callable(request)."""

    def __init__(self, routes=None, dns=None):
        self.routes = routes or {}
        self.dns = dns or {}
        self.requests = []

    def resolve(self, host):
        answer = self.dns.get(host, [PUBLIC])
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def handle(self, request: httpx.Request):
        self.requests.append((request.method, str(request.url)))
        spec = self.routes.get(str(request.url), 200)
        if callable(spec) and not isinstance(spec, type):
            spec = await spec(request)
        if isinstance(spec, BaseException):
            raise spec
        if isinstance(spec, tuple):
            code, headers = spec
            return httpx.Response(code, headers=headers)
        return httpx.Response(spec)

    def install(self, monkeypatch):
        monkeypatch.setattr(link_check, "_resolve", self.resolve)
        monkeypatch.setattr(link_check, "_make_client", lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(self.handle)))
        return self


def check(urls, **kw):
    return link_check.check_urls_sync(urls, **kw)


# ── classification ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("code,label", [
    (200, VERIFIED), (204, VERIFIED), (304, VERIFIED),
    (401, UNVERIFIED), (403, UNVERIFIED), (405, UNVERIFIED), (429, UNVERIFIED),
    (500, UNVERIFIED), (503, UNVERIFIED),
    (404, DEAD), (410, DEAD),
])
def test_status_code_labels(monkeypatch, code, label):
    url = "https://docs.example.org/page"
    Server({url: code}).install(monkeypatch)
    assert check([url]) == {url: label}


def test_redirect_to_a_live_page_is_verified(monkeypatch):
    a, b = "https://example.org/old", "https://example.org/new"
    s = Server({a: (301, {"location": "/new"}), b: 200}).install(monkeypatch)
    assert check([a]) == {a: VERIFIED}
    assert ("HEAD", b) in s.requests


def test_redirect_to_a_missing_page_is_dead(monkeypatch):
    a = "https://example.org/old"
    Server({a: (302, {"location": "https://example.org/gone"}),
            "https://example.org/gone": 404}).install(monkeypatch)
    assert check([a]) == {a: DEAD}


def test_more_than_three_redirects_is_unverified_and_stops(monkeypatch):
    routes = {f"https://example.org/{i}": (302, {"location": f"/{i + 1}"}) for i in range(10)}
    s = Server(routes).install(monkeypatch)
    assert check(["https://example.org/0"]) == {"https://example.org/0": UNVERIFIED}
    assert len(s.requests) == 4  # the first request plus MAX_REDIRECTS hops, no more
    assert link_check.MAX_REDIRECTS == 3


def test_head_refused_falls_back_to_get(monkeypatch):
    url = "https://example.org/no-head"

    async def by_method(request):
        return 405 if request.method == "HEAD" else 200

    s = Server({url: by_method}).install(monkeypatch)
    assert check([url]) == {url: VERIFIED}
    assert [m for m, _ in s.requests] == ["HEAD", "GET"]


def test_get_fallback_never_reads_the_body(monkeypatch):
    """The GET is streamed and closed at the headers: a body that would fail
    the moment it is read must not fail the check."""
    url = "https://example.org/huge"

    class Exploding(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise AssertionError("the response body was read")
            yield b""  # pragma: no cover

    async def by_method(request):
        if request.method == "HEAD":
            return 405
        return httpx.Response(200, stream=Exploding())

    async def handle(request):
        out = await by_method(request)
        return out if isinstance(out, httpx.Response) else httpx.Response(out)

    monkeypatch.setattr(link_check, "_resolve", lambda host: [PUBLIC])
    monkeypatch.setattr(link_check, "_make_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handle)))
    assert check([url]) == {url: VERIFIED}


def test_dns_failure_is_dead(monkeypatch):
    url = "https://no-such-host.invalid/x"
    s = Server(dns={"no-such-host.invalid": link_check.HostNotFound("x")}).install(monkeypatch)
    assert check([url]) == {url: DEAD}
    assert s.requests == []


def test_real_resolver_maps_gaierror_to_host_not_found(monkeypatch):
    import socket

    def boom(*a, **k):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    with pytest.raises(link_check.HostNotFound):
        link_check._system_resolve("no-such-host.invalid")


def test_connection_refused_is_dead(monkeypatch):
    url = "https://example.org/"
    Server({url: httpx.ConnectError("[Errno 111] Connection refused")}).install(monkeypatch)
    assert check([url]) == {url: DEAD}


def test_tls_failure_is_unverified_not_dead(monkeypatch):
    url = "https://example.org/"
    Server({url: httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")}).install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}


def test_timeout_is_unverified(monkeypatch):
    url = "https://slow.example.org/"
    Server({url: httpx.ReadTimeout("timed out")}).install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}


def test_unexpected_error_is_unverified(monkeypatch):
    url = "https://example.org/"
    Server({url: RuntimeError("checker bug")}).install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}


def test_duplicates_are_checked_once(monkeypatch):
    url = "https://example.org/"
    s = Server({url: 200}).install(monkeypatch)
    assert check([url, url, url]) == {url: VERIFIED}
    assert len(s.requests) == 1


def test_client_identifies_itself_and_never_follows_redirects_itself():
    kw = link_check._client_kwargs()
    assert "ai-path-link-check" in kw["headers"]["User-Agent"]
    assert kw["timeout"].connect <= 5 and kw["timeout"].read <= 5
    assert kw["follow_redirects"] is False


# ── SSRF guard ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.1/",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://0.0.0.0/",
    "file:///etc/passwd",
    "ftp://example.org/file",
    "javascript:alert(1)",
    "https:///no-host",
])
def test_ssrf_guard_never_fetches_and_labels_unverified(monkeypatch, url):
    s = Server().install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}
    assert s.requests == []


def test_hostname_resolving_to_a_private_address_is_refused(monkeypatch):
    url = "http://intranet.example.org/"
    s = Server(dns={"intranet.example.org": ["192.168.1.10"]}).install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}
    assert s.requests == []


def test_any_private_answer_among_several_is_refused(monkeypatch):
    url = "http://mixed.example.org/"
    s = Server(dns={"mixed.example.org": [PUBLIC, "10.1.2.3"]}).install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}
    assert s.requests == []


def test_public_url_redirecting_to_a_private_ip_is_not_followed(monkeypatch):
    start = "https://public.example.org/r"
    s = Server({start: (302, {"location": "http://10.0.0.5/admin"})}).install(monkeypatch)
    assert check([start]) == {start: UNVERIFIED}
    assert s.requests == [("HEAD", start)]  # the private hop was never requested


def test_redirect_to_a_hostname_on_a_private_address_is_not_followed(monkeypatch):
    start = "https://public.example.org/r"
    s = Server({start: (302, {"location": "http://metadata.internal/"})},
               dns={"metadata.internal": ["169.254.169.254"]}).install(monkeypatch)
    assert check([start]) == {start: UNVERIFIED}
    assert s.requests == [("HEAD", start)]


# ── bounded cost ────────────────────────────────────────────────────────────

def test_limits_are_within_the_plan():
    assert link_check.PER_URL_TIMEOUT <= 5
    assert link_check.DEADLINE <= 8
    assert link_check.MAX_REDIRECTS <= 3


def test_deadline_holds_against_a_hanging_server(monkeypatch):
    hang, fast = "https://hang.example.org/", "https://fast.example.org/"

    async def never(request):
        await asyncio.sleep(60)

    Server({hang: never, fast: 200}).install(monkeypatch)
    monkeypatch.setattr(link_check, "PER_URL_TIMEOUT", 30)  # only the deadline can stop it
    started = time.monotonic()
    out = check([hang, fast], deadline=0.5)
    elapsed = time.monotonic() - started
    assert out == {hang: UNVERIFIED, fast: VERIFIED}
    assert elapsed < 2.0


def test_per_url_timeout_holds_against_a_hanging_server(monkeypatch):
    hang = "https://hang.example.org/"

    async def never(request):
        await asyncio.sleep(60)

    Server({hang: never}).install(monkeypatch)
    monkeypatch.setattr(link_check, "PER_URL_TIMEOUT", 0.3)
    started = time.monotonic()
    assert check([hang], deadline=None) == {hang: UNVERIFIED}
    assert time.monotonic() - started < 2.0


def test_links_are_checked_concurrently(monkeypatch):
    urls = [f"https://site{i}.example.org/" for i in range(6)]

    async def slow(request):
        await asyncio.sleep(0.3)
        return 200

    Server({u: slow for u in urls}).install(monkeypatch)
    started = time.monotonic()
    assert set(check(urls).values()) == {VERIFIED}
    assert time.monotonic() - started < 1.2  # sequential would be 1.8 s or more


def test_check_urls_sync_works_inside_a_running_event_loop(monkeypatch):
    url = "https://example.org/"
    Server({url: 200}).install(monkeypatch)

    async def caller():
        return link_check.check_urls_sync([url])

    assert asyncio.run(caller()) == {url: VERIFIED}


# ── annotate_resources ──────────────────────────────────────────────────────

def test_annotate_labels_every_dict_and_keeps_legacy_strings(monkeypatch):
    ok, gone = "https://example.org/ok", "https://example.org/gone"
    Server({ok: 200, gone: 404}).install(monkeypatch)
    out = link_check.annotate_resources([
        {"title": "A", "url": ok, "type": "docs"},
        {"title": "B", "url": gone, "type": "video"},
        {"title": "C, no url", "type": "article"},
        "The Rust Book",
    ])
    assert [r["link_status"] for r in out[:3]] == [VERIFIED, DEAD, UNVERIFIED]
    assert all(r["checked_at"].endswith("+00:00") for r in out[:3])
    assert out[0]["title"] == "A" and out[0]["type"] == "docs"
    assert out[3] == "The Rust Book"


def test_annotate_degrades_to_unverified_when_the_checker_crashes(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("event loop exploded")

    monkeypatch.setattr(link_check, "check_urls_sync", boom)
    out = link_check.annotate_resources([{"title": "A", "url": "https://example.org/"}])
    assert out[0]["link_status"] == UNVERIFIED and out[0]["checked_at"]


# ── stored counts ───────────────────────────────────────────────────────────

def test_stored_link_counts():
    columns = [
        json.dumps([{"url": "https://a", "link_status": "verified"},
                    {"url": "https://b", "link_status": "dead"},
                    {"url": "https://c"}]),                      # pre-AP50 -> unchecked
        json.dumps([{"url": "https://d", "link_status": "unverified"},
                    {"url": "https://e", "link_status": "bogus"},  # unknown -> unchecked
                    {"title": "no url"}, "a plain string"]),      # not links: not counted
        "not json", None, json.dumps({"not": "a list"}),
    ]
    assert link_check.stored_link_counts(columns) == {
        "verified": 1, "unverified": 1, "dead": 1, "unchecked": 2, "total": 5}


# ── wired into enrichment ───────────────────────────────────────────────────

GOOD, GONE = "https://docs.example.org/guide", "https://example.org/removed"
ENRICHMENT = [
    {"title": "Guide", "url": GOOD, "type": "docs"},
    {"title": "Old talk", "url": GONE, "type": "video"},
]


def _fake_model(monkeypatch, n_milestones=2):
    """llm.chat_json scripted: the main model writes the path, the light model the
    resources. Returns the list every call is appended to."""
    import llm

    calls = []

    def chat_json(system, user, json_object=True, light=False, **kw):
        calls.append("light" if light else "main")
        if light:
            return json.dumps(ENRICHMENT)
        return json.dumps({
            "path_title": "Rust", "path_description": "d", "category": "Programming",
            "milestones": [{"title": f"M{i}", "description": "d", "estimated_hours": 1,
                            "resources": []} for i in range(n_milestones)],
        })

    monkeypatch.setattr(llm, "provider", lambda: "gemini")
    monkeypatch.setattr(llm, "resolved_model", lambda light=False: "test-model")
    monkeypatch.setattr(llm, "chat_json", chat_json)
    return calls


def _generate_and_read(client):
    r = client.post("/api/generate", json={
        "goal": "Learn Rust", "experience_level": "beginner",
        "time_commitment": "5-10 hours/week"})
    assert r.status_code == 200, r.text
    path = client.get(f"/api/paths/{r.json()['id']}")
    assert path.status_code == 200, path.text
    return path.json()


def test_generation_stores_a_label_on_every_enriched_resource(monkeypatch):
    from fastapi.testclient import TestClient
    from main import app

    _fake_model(monkeypatch)
    Server({GOOD: 200, GONE: 404}).install(monkeypatch)
    with TestClient(app) as client:
        path = _generate_and_read(client)
    seen = []
    for m in path["milestones"]:
        resources = [json.loads(r) for r in m["resources"]]
        assert len(resources) == 2
        for r in resources:
            assert r["link_status"] in (VERIFIED, DEAD)
            assert r["checked_at"]
            seen.append((r["url"], r["link_status"]))
    assert set(seen) == {(GOOD, VERIFIED), (GONE, DEAD)}


def test_link_checking_adds_zero_model_calls(monkeypatch):
    """The same generation with and without the checker makes the same calls."""
    from fastapi.testclient import TestClient
    from main import app

    Server({GOOD: 200, GONE: 404}).install(monkeypatch)
    with_check = _fake_model(monkeypatch)
    with TestClient(app) as client:
        _generate_and_read(client)

    from database import Base, engine  # fresh rows (and no cache hit) for the second run
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setattr(link_check, "annotate_resources", lambda resources: resources)
    without_check = _fake_model(monkeypatch)
    with TestClient(app) as client:
        _generate_and_read(client)

    assert with_check == without_check == ["main", "light", "light"]


def test_a_checker_crash_keeps_the_enrichment(monkeypatch):
    import ai_service
    from conftest import peek
    from models import LearningPath, Milestone

    _fake_model(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("checker exploded")

    monkeypatch.setattr(link_check, "check_urls_sync", boom)

    def seed(db):
        p = LearningPath(title="P", description="d", experience_level="beginner",
                         time_commitment="5h")
        db.add(p)
        db.flush()
        m = Milestone(learning_path_id=p.id, title="M", description="d", order=0,
                      estimated_hours=1, resources="[]")
        db.add(m)
        db.commit()
        return m.id

    m_id = peek(seed)
    ai_service.enrich_milestone_resources(m_id, "M", "d", "goal")
    stored = json.loads(peek(lambda db: db.get(Milestone, m_id).resources))
    assert [r["url"] for r in stored] == [GOOD, GONE]
    assert {r["link_status"] for r in stored} == {UNVERIFIED}


# ── found during the AP50 browser walk: the streaming endpoint lost the anon cookie ──

def test_streaming_generation_sets_the_anonymous_owner_cookie(monkeypatch):
    """POST /api/generate/stream (the endpoint the UI calls) must hand an anonymous
    visitor the ap_anon_id cookie, or their new path is not theirs after a reload."""
    from fastapi.testclient import TestClient
    from main import app

    _fake_model(monkeypatch)
    with TestClient(app) as client:
        r = client.post("/api/generate/stream", json={
            "goal": "Learn Rust", "experience_level": "beginner",
            "time_commitment": "5-10 hours/week"})
        assert r.status_code == 200
        assert "event: done" in r.text
        assert "ap_anon_id" in r.headers.get("set-cookie", "")
        listed = client.get("/api/paths").json()
        assert len(listed) == 1
        assert client.get(f"/api/paths/{listed[0]['id']}").status_code == 200


# ── GET /api/admin/usage: the `links` block ─────────────────────────────────

def _seed_links():
    from conftest import peek
    from models import LearningPath, Milestone

    def seed(db):
        p = LearningPath(title="P", description="d", experience_level="beginner",
                         time_commitment="5h")
        db.add(p)
        db.flush()
        cols = [
            [{"url": "https://a", "link_status": "verified"},
             {"url": "https://b", "link_status": "verified"},
             {"url": "https://c", "link_status": "dead"}],
            [{"url": "https://d", "link_status": "unverified"},
             {"url": "https://e"}],                     # stored before AP50
            ["The Rust Book"],                          # plain string: not a link
        ]
        for i, c in enumerate(cols):
            db.add(Milestone(learning_path_id=p.id, title=f"M{i}", description="d",
                             order=i, estimated_hours=1, resources=json.dumps(c)))
        db.commit()

    peek(seed)


def test_admin_usage_links_block_needs_the_secret(monkeypatch):
    from fastapi.testclient import TestClient
    from main import app

    monkeypatch.setenv("CRON_SECRET", "s3cret")
    _seed_links()
    with TestClient(app) as client:
        assert client.get("/api/admin/usage").status_code == 401
        r = client.get("/api/admin/usage", headers={"X-Cron-Secret": "wrong"})
        assert r.status_code == 401
        assert "links" not in r.text


def test_admin_usage_links_block_counts_the_stored_rows(monkeypatch):
    from fastapi.testclient import TestClient
    from main import app

    monkeypatch.setenv("CRON_SECRET", "s3cret")
    _seed_links()
    with TestClient(app) as client:
        r = client.get("/api/admin/usage", headers={"X-Cron-Secret": "s3cret"})
    assert r.status_code == 200
    body = r.json()
    assert body["links"] == {"verified": 2, "unverified": 1, "dead": 1,
                             "unchecked": 1, "total": 5, "milestones_scanned": 3,
                             "scan_cap": 5000, "capped": False}
    assert "per_model" in body  # the AP36 payload is unchanged around it


def test_admin_usage_is_still_inside_the_route_guard():
    import routes
    assert ("GET", "/admin/usage") in routes._IDLESS_READS


# ── backend/verify_links.py --report ────────────────────────────────────────

def _report_db(tmp_path):
    import sqlite3
    db = tmp_path / "report.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE milestones (id INTEGER PRIMARY KEY, resources TEXT)")
    rows = [
        [{"url": "https://docs.example.org/ok", "link_status": "verified"},
         {"url": "https://example.org/gone", "link_status": "verified"}],  # rotted since
        [{"url": "https://news.example.org/blocked"},                      # pre-AP50
         {"url": "https://docs.example.org/ok", "link_status": "verified"}],
        ["a plain string"],
    ]
    con.executemany("INSERT INTO milestones (resources) VALUES (?)",
                    [(json.dumps(r),) for r in rows])
    con.commit()
    con.close()
    return db


def test_verify_links_report_counts_and_never_writes(monkeypatch, tmp_path, capsys):
    import verify_links

    db = _report_db(tmp_path)
    before = db.read_bytes()
    Server({"https://docs.example.org/ok": 200, "https://example.org/gone": 404,
            "https://news.example.org/blocked": 403}).install(monkeypatch)
    out_json = tmp_path / "r.json"
    rc = verify_links.main(["--report", "--database-url", f"sqlite:///{db.as_posix()}",
                            "--json", str(out_json)])
    assert rc == 0
    r = json.loads(out_json.read_text())
    assert r["milestones"] == 3 and r["links"] == 4 and r["distinct_urls"] == 3
    assert r["stored"] == {"verified": 3, "unverified": 0, "dead": 0, "unchecked": 1, "total": 4}
    assert r["live"] == {"verified": 1, "unverified": 1, "dead": 1, "total": 3}
    printed = capsys.readouterr().out
    assert "33.3%" in printed and "read-only" in printed
    assert db.read_bytes() == before


def test_verify_links_opens_sqlite_read_only(tmp_path):
    import sqlalchemy
    import verify_links

    db = _report_db(tmp_path)
    engine = verify_links._engine(f"sqlite:///{db.as_posix()}")
    try:
        with engine.connect() as conn, pytest.raises(sqlalchemy.exc.OperationalError):
            conn.execute(sqlalchemy.text("DELETE FROM milestones"))
    finally:
        engine.dispose()


def test_verify_links_stored_only_makes_no_requests(monkeypatch, tmp_path):
    import verify_links

    db = _report_db(tmp_path)
    s = Server().install(monkeypatch)
    assert verify_links.main(["--report", "--stored-only",
                              "--database-url", f"sqlite:///{db.as_posix()}"]) == 0
    assert s.requests == []


def test_verify_links_refuses_without_a_database(monkeypatch):
    import verify_links

    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert verify_links.main(["--report"]) == 2


# ── code review, 2026-11-25 ─────────────────────────────────────────────────

def test_deadline_holds_against_a_resolver_that_never_answers(monkeypatch):
    """A stuck DNS lookup runs on a worker thread that cannot be cancelled. It must
    not hold check_urls_sync past the deadline (asyncio.run joins its DEFAULT
    executor on exit, so the lookup must not run there)."""
    import threading

    release = threading.Event()

    def stuck(host):
        release.wait(10)
        return [PUBLIC]

    Server().install(monkeypatch)
    monkeypatch.setattr(link_check, "_resolve", stuck)
    started = time.monotonic()
    try:
        out = check(["https://slow-dns.example.org/"], deadline=0.5)
    finally:
        release.set()
    assert out == {"https://slow-dns.example.org/": UNVERIFIED}
    assert time.monotonic() - started < 2.0


def test_annotate_survives_a_non_string_url(monkeypatch):
    Server({"https://example.org/": 200}).install(monkeypatch)
    out = link_check.annotate_resources([
        {"title": "list url", "url": ["https://example.org/"], "type": "docs"},
        {"title": "ok", "url": "https://example.org/", "type": "docs"},
    ])
    assert [r["link_status"] for r in out] == [UNVERIFIED, VERIFIED]


def test_verify_links_ignores_a_query_string_and_stays_read_only(tmp_path):
    import sqlalchemy
    import verify_links

    db = _report_db(tmp_path)
    engine = verify_links._engine(f"sqlite:///{db.as_posix()}?check_same_thread=false")
    try:
        with engine.connect() as conn:
            assert conn.execute(sqlalchemy.text("SELECT count(*) FROM milestones")).scalar() == 3
            with pytest.raises(sqlalchemy.exc.OperationalError):
                conn.execute(sqlalchemy.text("DELETE FROM milestones"))
    finally:
        engine.dispose()


def test_verify_links_refuses_an_in_memory_database():
    import verify_links

    with pytest.raises(SystemExit):
        verify_links._engine("sqlite://")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1\@public.example.org/",
    "http://public.example.org\@127.0.0.1/",
    "http://public.example.org/\r\nHost: 127.0.0.1",
    "http://a@b@127.0.0.1/",
])
def test_tricky_authorities_are_refused_without_a_request(monkeypatch, url):
    """review, 2026-11-25: the guard and httpx must never judge different hosts."""
    s = Server().install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}
    assert s.requests == []


def test_client_ignores_proxy_environment():
    assert link_check._client_kwargs()["trust_env"] is False


# ── independent review, 2026-11-30 ──────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "javascript:alert(document.cookie)", "JavaScript:alert(1)",
    "data:text/html,<script>alert(1)</script>", "ftp://example.org/x", "/relative/path",
])
def test_annotate_labels_non_http_urls_dead_without_a_request(monkeypatch, url):
    s = Server().install(monkeypatch)
    out = link_check.annotate_resources([{"title": "x", "url": url, "type": "docs"}])
    assert out[0]["link_status"] == DEAD
    assert s.requests == []


@pytest.mark.parametrize("url", [
    "http://example.org:8080/", "https://example.org:22/", "http://example.org:6379/",
    "http://example.org:99999/",
])
def test_non_default_ports_are_refused_without_a_request(monkeypatch, url):
    s = Server().install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}
    assert s.requests == []


def test_default_ports_are_allowed(monkeypatch):
    urls = ["http://example.org:80/a", "https://example.org:443/b"]
    Server().install(monkeypatch)
    assert set(check(urls).values()) == {VERIFIED}


def test_nat64_addresses_are_not_public(monkeypatch):
    assert link_check._is_public("64:ff9b::7f00:1") is False       # wraps 127.0.0.1
    assert link_check._is_public("64:ff9b::808:808") is False      # even a public v4
    url = "http://nat64.example.org/"
    s = Server(dns={"nat64.example.org": ["64:ff9b::a9fe:a9fe"]}).install(monkeypatch)
    assert check([url]) == {url: UNVERIFIED}
    assert s.requests == []


def test_admin_usage_links_scan_is_capped_and_says_so(monkeypatch):
    from fastapi.testclient import TestClient
    import routes
    from main import app

    monkeypatch.setenv("CRON_SECRET", "s3cret")
    monkeypatch.setattr(routes, "ADMIN_LINKS_SCAN_CAP", 2)
    _seed_links()  # 3 milestones; the newest two are the 1-link + plain-string rows
    with TestClient(app) as client:
        links = client.get("/api/admin/usage", headers={"X-Cron-Secret": "s3cret"}).json()["links"]
    assert links["capped"] is True and links["milestones_scanned"] == 2 and links["scan_cap"] == 2
    assert links["total"] == 2  # only the newest two milestones' links: d (unverified) + e
