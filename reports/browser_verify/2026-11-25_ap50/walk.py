"""AP50 browser walk against stub_server.py + the Vite dev server.

Usage: python walk.py <base_url> <db_path> <out_dir>

Generates a path, waits for background enrichment, marks one milestone's links as
pre-AP50 (no link_status) in the SQLite file, reopens the path and checks every
badge state, the dead-link styling and the conditional disclaimer. Writes
screenshots and walk.json to <out_dir>; exits 1 on any failed check.
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE, DB, OUT = sys.argv[1], sys.argv[2], Path(sys.argv[3])
OUT.mkdir(parents=True, exist_ok=True)
steps, failures = [], 0
console_errors = []


def ok(name, cond, detail=""):
    global failures
    steps.append({"step": name, "pass": bool(cond), "detail": detail})
    failures += 0 if cond else 1
    print(("PASS  " if cond else "FAIL  ") + name + (f"  ({detail})" if detail else ""))


def chips(page, details_id):
    return page.eval_on_selector_all(f"#{details_id} .resource-chip", """els => els.map(e => ({
        cls: e.className, text: e.innerText.replace(/\\s+/g, ' ').trim(),
        title: e.getAttribute('title') || '',
        strike: getComputedStyle(e.querySelector('.resource-title') || e).textDecorationLine,
    }))""")


def disclaimer(page, details_id):
    return page.locator(f"#{details_id} .resource-disclaimer").count()


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append(str(e)))

    page.goto(BASE)
    page.fill("#goal", "Python for data analysis")
    page.click("button[type=submit]")
    page.wait_for_selector(".milestone-toggle", timeout=30000)
    ok("generation renders milestones", page.locator(".milestone-toggle").count() >= 4)

    # The labels must arrive on the freshly generated path without a reload.
    started = time.monotonic()
    first = page.locator(".milestone-toggle").first
    first.click()
    try:
        page.wait_for_selector(f"#{first.get_attribute('aria-controls')} .link-status", timeout=20000)
        arrived = True
    except Exception:
        arrived = False
    ok("labels appear on the fresh path without a reload", arrived,
       f"{time.monotonic() - started:.1f}s after the path rendered")
    first.click()  # collapse again

    # Enrichment runs as BackgroundTasks after the response; wait until it lands.
    for _ in range(40):
        rows = sqlite3.connect(DB).execute("SELECT title, resources FROM milestones ORDER BY id").fetchall()
        if all("link_status" in (r or "") for t, r in rows if not t.startswith("Control Flow")):
            break
        time.sleep(0.5)

    # A pre-AP50 row: same resources, no link_status / checked_at.
    con = sqlite3.connect(DB)
    t, raw = con.execute("SELECT title, resources FROM milestones WHERE \"order\" = 2").fetchone()
    legacy = [{k: v for k, v in r.items() if k not in ("link_status", "checked_at")} for r in json.loads(raw)]
    con.execute("UPDATE milestones SET resources = ? WHERE \"order\" = 2", (json.dumps(legacy),))
    con.commit()
    con.close()

    page.reload()
    page.click("text=Continue")
    page.wait_for_selector(".milestone-toggle")
    toggles = page.locator(".milestone-toggle")
    ids = [toggles.nth(i).get_attribute("aria-controls") for i in range(toggles.count())]

    # Milestone 1: one chip per label.
    toggles.nth(0).click()
    page.wait_for_selector(f"#{ids[0]} .resource-chip")
    c = chips(page, ids[0])
    texts = " | ".join(x["text"] for x in c)
    ok("verified chip shows text 'Link checked'", any("resource-chip--verified" in x["cls"] and "Link checked" in x["text"] for x in c), texts)
    ok("dead chip shows text 'Broken link'", any("resource-chip--dead" in x["cls"] and "Broken link" in x["text"] for x in c), texts)
    ok("blocked (403) chip shows 'Unconfirmed', not broken", any("resource-chip--unverified" in x["cls"] and "Unconfirmed" in x["text"] for x in c), texts)
    ok("dead chip title is struck through", any("dead" in x["cls"] and "line-through" in x["strike"] for x in c))
    ok("tooltip carries the explanation and the check date", all("Checked " in x["title"] for x in c), c[0]["title"])
    ok("disclaimer shown when a link is not verified", disclaimer(page, ids[0]) == 1)
    hostile = page.eval_on_selector_all(f"#{ids[0]} .resource-chip", """els => els
        .filter(e => e.innerText.includes('Hostile link'))
        .map(e => ({tag: e.tagName, href: e.getAttribute('href'), text: e.innerText}))""")
    ok("javascript: URL renders as plain text, labelled broken, never a link",
       len(hostile) == 1 and hostile[0]["tag"] == "SPAN" and hostile[0]["href"] is None
       and "Broken link" in hostile[0]["text"], str(hostile))
    js_links = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href')).filter(h => !/^(https?:|\/|#|mailto:)/i.test(h))")
    ok("no anchor on the page has a non-http(s) href", js_links == [], str(js_links))
    page.locator(f"#{ids[0]}").screenshot(path=str(OUT / "01_three_states.png"))

    # Milestone 2: legacy plain strings (enrichment reply was not a list).
    toggles.nth(1).click()
    page.wait_for_selector(f"#{ids[1]} .resource-chip")
    c = chips(page, ids[1])
    ok("legacy string resources render as plain chips", c and all("resource-chip--plain" in x["cls"] for x in c), " | ".join(x["text"] for x in c))
    ok("no disclaimer when there are no links", disclaimer(page, ids[1]) == 0)

    # Milestone 3: pre-AP50 dict resource, no link_status.
    toggles.nth(2).click()
    page.wait_for_selector(f"#{ids[2]} .resource-chip")
    c = chips(page, ids[2])
    ok("pre-AP50 link reads 'Not checked'", c and all("resource-chip--unchecked" in x["cls"] and "Not checked" in x["text"] for x in c), " | ".join(x["text"] for x in c))
    ok("disclaimer shown for an unchecked link", disclaimer(page, ids[2]) == 1)
    page.locator(f"#{ids[2]}").screenshot(path=str(OUT / "02_not_checked.png"))

    # Milestone 4: every link verified.
    toggles.nth(3).click()
    page.wait_for_selector(f"#{ids[3]} .resource-chip")
    c = chips(page, ids[3])
    ok("all-verified milestone shows only 'Link checked'", c and all("Link checked" in x["text"] for x in c))
    ok("no disclaimer when every link is verified", disclaimer(page, ids[3]) == 0)
    page.locator(f"#{ids[3]}").screenshot(path=str(OUT / "03_all_verified.png"))

    ok("no console errors", not console_errors, "; ".join(console_errors)[:300])
    browser.close()

(OUT / "walk.json").write_text(json.dumps({"steps": steps, "console_errors": console_errors}, indent=2), encoding="utf-8")
print(f"{len(steps) - failures}/{len(steps)} passed")
sys.exit(1 if failures else 0)
