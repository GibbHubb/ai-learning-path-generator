"""AP50 review — a model-chosen resource URL must never become a `javascript:` or
`data:` link.

React renders `href={obj.url}` as given (it only warns about `javascript:`), and the
URL comes straight from model output, so a hostile or confused reply would put a
script one click away, on the public share page too. Static guard in the style of
test_frontend_a11y_ap40.py: every JSX href built from a `.url` must go through
`isHttpUrl`, and the Markdown export must check before it writes a link.
Each scanner has a CONTROL so a scanner that matches nothing cannot pass.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"
JSX_FILES = sorted(SRC.rglob("*.jsx"))
SAFE_URL = SRC / "utils" / "safeUrl.js"
EXPORT_MD = SRC / "utils" / "exportMarkdown.js"

_HREF = re.compile(r"href=\{([^}]*)\}")


def _unguarded_url_hrefs(src: str) -> list[int]:
    """Line numbers of href={...} expressions that use a `.url` without isHttpUrl."""
    bad = []
    for m in _HREF.finditer(src):
        expr = m.group(1)
        if ".url" in expr and "isHttpUrl(" not in expr:
            bad.append(src.count("\n", 0, m.start()) + 1)
    return bad


def test_control_flags_a_raw_model_url_href():
    assert _unguarded_url_hrefs('<a href={obj.url} target="_blank">') == [1]


def test_control_accepts_a_guarded_href():
    assert _unguarded_url_hrefs("<a href={isHttpUrl(obj.url) ? obj.url : undefined}>") == []


def test_the_scanner_sees_the_resource_chips():
    seen = sum(len(_HREF.findall(p.read_text(encoding="utf-8"))) for p in JSX_FILES)
    guarded = sum(p.read_text(encoding="utf-8").count("isHttpUrl(") for p in JSX_FILES)
    assert seen > 0 and guarded >= 2  # LearningPath and SharePathPage


@pytest.mark.parametrize("path", JSX_FILES, ids=lambda p: p.name)
def test_no_href_uses_an_unchecked_url(path):
    assert _unguarded_url_hrefs(path.read_text(encoding="utf-8")) == []


def test_is_http_url_allows_only_http_and_https():
    src = SAFE_URL.read_text(encoding="utf-8")
    pattern = re.search(r"const HTTP_URL = /(.+)/(\w*);", src)
    assert pattern, "HTTP_URL regex not found in safeUrl.js"
    rx = re.compile(pattern.group(1).replace("\/", "/"), re.I if "i" in pattern.group(2) else 0)
    for ok in ("https://docs.python.org/3/", "http://example.org", "HTTPS://EXAMPLE.ORG"):
        assert rx.search(ok), ok
    for bad in ("javascript:alert(1)", "data:text/html,<script>", "JaVaScRiPt:x",
                " javascript:x", "//evil.example", "ftp://x", "vbscript:x"):
        assert not rx.search(bad), bad


def test_markdown_export_checks_the_url_before_linking():
    src = EXPORT_MD.read_text(encoding="utf-8")
    assert "isHttpUrl(obj.url)" in src
    link = src.index("](${obj.url})")
    guard = src.rfind("isHttpUrl(obj.url)", 0, link)
    assert 0 <= guard < link
