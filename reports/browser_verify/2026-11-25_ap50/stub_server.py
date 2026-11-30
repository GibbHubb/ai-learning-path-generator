"""AP50 browser check: the REAL app on a throwaway SQLite DB, model and network scripted.

Usage: python stub_server.py <port> <db_path>

* generation: the AP39 `py-data` fixture (6 milestones, plain-string resources).
* enrichment: milestone 1 gets three links (one per label) plus a javascript: URL, milestones 2+ get one
  verified link, except "Control Flow & Complex Data Structures", whose enrichment reply is
  not a list, so it keeps the legacy plain-string resources.
* link checks: link_check's DNS and HTTP are an in-process fake: /ok -> 200,
  /gone -> 404, /blocked -> 403. Nothing leaves the machine.
The walk then strips link_status from one milestone's stored resources directly in
the SQLite file, which is what a pre-AP50 row looks like ("Not checked").
"""
import json
import os
import sys
from pathlib import Path

import httpx

port, db_path = int(sys.argv[1]), sys.argv[2]
BACKEND = Path(__file__).resolve().parents[3] / "backend"
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)
os.environ["DATABASE_URL"] = f"sqlite:///{Path(db_path).as_posix()}"
os.environ["ENVIRONMENT"] = "development"
os.environ["GEMINI_API_KEY"] = "stub-not-a-real-key"
os.environ.pop("RESEND_API_KEY", None)

import link_check  # noqa: E402
import llm  # noqa: E402

FIX = json.loads((BACKEND / "evals" / "fixtures" / "py-data.json").read_text(encoding="utf-8"))


def fake_chat_json(system, user, **kwargs):
    if "learning resource curator" in user:
        if "Python Basics" in user:
            return json.dumps([
                {"title": "Python.org tutorial", "url": "https://docs.example.org/ok", "type": "docs"},
                {"title": "Retired course page", "url": "https://courses.example.org/gone", "type": "video"},
                {"title": "Members-only article", "url": "https://news.example.org/blocked", "type": "article"},
                {"title": "Hostile link", "url": "javascript:alert(document.cookie)", "type": "docs"},
            ])
        if "Control Flow" in user:
            return json.dumps({"not": "a list"})
        return json.dumps([{"title": "Official docs", "url": "https://docs.example.org/ok", "type": "docs"}])
    return json.dumps(FIX["response"], ensure_ascii=False)


def fake_http(request):
    path = request.url.path
    return httpx.Response({"/ok": 200, "/gone": 404, "/blocked": 403}.get(path, 200))


llm.chat_json = fake_chat_json
link_check._resolve = lambda host: ["93.184.215.14"]
link_check._make_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake_http))

import uvicorn  # noqa: E402

uvicorn.run("main:app", host="127.0.0.1", port=port, log_level="warning")
