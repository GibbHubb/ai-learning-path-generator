"""AP50 — how many of the stored AI-suggested links actually resolve? Read-only.

    python backend/verify_links.py --report                        # uses DATABASE_URL
    python backend/verify_links.py --report --database-url URL
    python backend/verify_links.py --report --stored-only          # no network: stored labels only
    python backend/verify_links.py --report --json out.json

Reads every milestone's `resources`, re-checks each distinct link with the same
checker enrichment uses (backend/link_check.py: SSRF guard, 4 s per URL, at most
3 redirects, no response body read), and prints total and per-label counts and
percentages. It also prints the labels already stored on those rows.

It never writes. On Postgres the transaction is declared READ ONLY before the one
SELECT, and it is rolled back at the end; on SQLite the file is opened read-only.
No model calls.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import create_engine, make_url, text  # noqa: E402

import link_check  # noqa: E402

LIVE_LABELS = (link_check.VERIFIED, link_check.UNVERIFIED, link_check.DEAD)


def _engine(url: str):
    if url.startswith("sqlite"):
        path = make_url(url).database
        if not path or path == ":memory:":
            raise SystemExit("refusing: an in-memory SQLite database has no stored links")
        # mode=ro: the driver itself refuses any write. Any query string on the
        # original URL is dropped on purpose; it cannot weaken mode=ro.
        return create_engine(f"sqlite:///file:{path}?mode=ro&uri=true")
    return create_engine(url, pool_size=1, max_overflow=0)


def read_resource_columns(url: str) -> list:
    engine = _engine(url)
    try:
        with engine.connect() as conn:
            if engine.dialect.name == "postgresql":
                conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = [r[0] for r in conn.execute(text("SELECT resources FROM milestones"))]
            conn.rollback()
        return rows
    finally:
        engine.dispose()


def stored_urls(columns) -> list[str]:
    urls = []
    for raw in columns:
        for r in link_check.stored_resources(raw):
            if isinstance(r, dict) and isinstance(r.get("url"), str) and r["url"]:
                urls.append(r["url"])
    return urls


def pct(n: int, total: int) -> str:
    return f"{(100.0 * n / total):.1f}%" if total else "n/a"


def report(columns, live: bool = True) -> dict:
    out = {"date": time.strftime("%Y-%m-%d"), "milestones": len(columns),
           "stored": link_check.stored_link_counts(columns)}
    urls = stored_urls(columns)
    out["links"] = len(urls)
    out["distinct_urls"] = len(set(urls))
    if live:
        started = time.monotonic()
        labels = link_check.check_urls_sync(urls, deadline=None, concurrency=8)
        out["live"] = {s: sum(1 for v in labels.values() if v == s) for s in LIVE_LABELS}
        out["live"]["total"] = len(labels)
        out["live_seconds"] = round(time.monotonic() - started, 1)
    return out


def print_report(r: dict) -> None:
    print(f"AP50 link report, {r['date']}: {r['milestones']} milestones, "
          f"{r['links']} links ({r['distinct_urls']} distinct URLs)")
    s = r["stored"]
    print("\nstored labels (as written at enrichment time):")
    for k in link_check.STATUSES:
        print(f"  {k:<11} {s[k]:>6}  {pct(s[k], s['total']):>6}")
    if "live" in r:
        lv = r["live"]
        print(f"\nre-checked now ({lv['total']} distinct URLs, {r['live_seconds']}s):")
        for k in LIVE_LABELS:
            print(f"  {k:<11} {lv[k]:>6}  {pct(lv[k], lv['total']):>6}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", action="store_true", required=True,
                    help="print the report (the only mode; required so intent is explicit)")
    ap.add_argument("--database-url", help="defaults to DATABASE_URL")
    ap.add_argument("--stored-only", action="store_true", help="skip the live re-check")
    ap.add_argument("--json", metavar="PATH", help="also write the report as JSON")
    args = ap.parse_args(argv)

    url = args.database_url or os.environ.get("DATABASE_URL")
    if not url:
        print("refusing: pass --database-url or set DATABASE_URL", file=sys.stderr)
        return 2
    # The host only: never print credentials.
    where = "sqlite file" if url.startswith("sqlite") else (urlsplit(url).hostname or "?")
    print(f"reading {where} (read-only)")

    r = report(read_resource_columns(url), live=not args.stored_only)
    print_report(r)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
