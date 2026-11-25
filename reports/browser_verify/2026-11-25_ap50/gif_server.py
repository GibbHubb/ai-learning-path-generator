"""AP50 README GIF: the real app on a throwaway SQLite DB, with the MODEL scripted
and the LINK CHECKS real (they go to the internet).

Usage: python gif_server.py <port> <db_path>

* generation: the AP39 `py-data` fixture (recorded from gemini-3.6-flash on 2026-11-25).
* enrichment: real public URLs per milestone, plus one invented docs URL on the
  first milestone, the kind of plausible-but-missing page a model can suggest,
  so the recording shows a "Broken link" label produced by the real checker.
Nothing is written anywhere but <db_path>; no model is called.
"""
import json
import os
import sys
from pathlib import Path

port, db_path = int(sys.argv[1]), sys.argv[2]
BACKEND = Path(__file__).resolve().parents[3] / "backend"
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)
os.environ["DATABASE_URL"] = f"sqlite:///{Path(db_path).as_posix()}"
os.environ["ENVIRONMENT"] = "development"
os.environ["GEMINI_API_KEY"] = "stub-not-a-real-key"
os.environ.pop("RESEND_API_KEY", None)

import llm  # noqa: E402

FIX = json.loads((BACKEND / "evals" / "fixtures" / "py-data.json").read_text(encoding="utf-8"))

RESOURCES = {
    "Python Basics": [
        {"title": "The Python Tutorial", "url": "https://docs.python.org/3/tutorial/", "type": "docs"},
        {"title": "Automate the Boring Stuff with Python", "url": "https://automatetheboringstuff.com/", "type": "article"},
        {"title": "Python for Data: Fundamentals", "url": "https://docs.python.org/3/tutorial/data-fundamentals.html", "type": "docs"},
    ],
    "Control Flow": [
        {"title": "Python data structures", "url": "https://docs.python.org/3/tutorial/datastructures.html", "type": "docs"},
    ],
    "NumPy": [
        {"title": "NumPy: the absolute basics", "url": "https://numpy.org/doc/stable/user/absolute_beginners.html", "type": "docs"},
    ],
    "Pandas": [
        {"title": "10 minutes to pandas", "url": "https://pandas.pydata.org/docs/user_guide/10min.html", "type": "docs"},
    ],
}


def fake_chat_json(system, user, **kwargs):
    if "learning resource curator" in user:
        for title, res in RESOURCES.items():
            if title in user.split("(description:")[0]:  # the milestone title only
                return json.dumps(res)
        return json.dumps([{"title": "Kaggle Learn", "url": "https://www.kaggle.com/learn", "type": "article"}])
    return json.dumps(FIX["response"], ensure_ascii=False)


llm.chat_json = fake_chat_json

import uvicorn  # noqa: E402

uvicorn.run("main:app", host="127.0.0.1", port=port, log_level="warning")
