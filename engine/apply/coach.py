"""Claude coaches the local model.

The local model answers form questions first. Whatever it cannot answer well (no answer, the question echoed back,
a guess) is written to data/escalations.jsonl. Claude, supervising the run, answers those with `jobs coach`; each
answer goes into qa_memory (exact repeats are answered with no model call) and into data/examples.jsonl, from which
the closest examples are shown to the local model on similar questions, so the same kind of question is handled
locally next time.
"""
import functools
import json

import numpy as np

from engine.core import db
from engine.apply.intents import intent_of
from engine.apply.teach import fingerprint

ESC = lambda: db.DATA / "escalations.jsonl"
EXAMPLES = lambda: db.DATA / "examples.jsonl"


def _read(path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def escalate(job, q, kind, options, local, reason):
    """Record a question the local model could not handle (once per question while it is open)."""
    fp = fingerprint(q)
    if not fp or any(e["fp"] == fp and e["status"] == "open" for e in _read(ESC())):
        return
    with ESC().open("a") as f:
        f.write(json.dumps({"fp": fp, "at": db.now()[:16], "status": "open", "q": q[:400], "kind": kind,
                            "options": options, "local": local, "reason": reason,
                            "company": job.get("company", ""), "title": job.get("title", ""),
                            "url": job.get("url") or job.get("job_id") or ""}) + "\n")


def open_items():
    return [e for e in _read(ESC()) if e["status"] == "open"]


def teach(con, q, a, kind="text", why=""):
    """Claude's answer: remembered exactly, kept as an example for similar questions, escalation closed."""
    fp = fingerprint(q)
    stamp = db.now()
    row = con.execute("SELECT fingerprint FROM qa_memory WHERE fingerprint=?", (fp,)).fetchone()
    if row:
        con.execute("UPDATE qa_memory SET answer=?, question=?, varies=0, last_seen=? WHERE fingerprint=?", (a, q, stamp, fp))
    else:
        con.execute("INSERT INTO qa_memory (fingerprint, question, kind, options, answer, intent, hosts, first_seen, last_seen)"
                    " VALUES (?,?,?,?,?,?,?,?,?)", (fp, q, kind, None, a, intent_of(q), json.dumps(["claude"]), stamp, stamp))
    con.commit()
    examples = [e for e in _read(EXAMPLES()) if e["fp"] != fp] + [{"fp": fp, "q": q, "a": a, "why": why, "at": stamp[:16]}]
    EXAMPLES().write_text("".join(json.dumps(e) + "\n" for e in examples))
    items = _read(ESC())
    for e in items:
        if e["fp"] == fp and e["status"] == "open":
            e["status"], e["answer"] = "taught", a
    ESC().write_text("".join(json.dumps(e) + "\n" for e in items))
    _vectors.cache_clear()


@functools.lru_cache(maxsize=1)
def _vectors():
    ex = _read(EXAMPLES())
    if not ex:
        return [], None
    from engine.match.embed import embed
    return ex, embed([e["q"] for e in ex])


def similar(q, k=4, floor=0.62):
    """Claude's earlier answers to the questions most like this one, for the local model's prompt."""
    ex, vecs = _vectors()
    if not ex:
        return []
    from engine.match.embed import embed
    sims = vecs @ embed([q])[0]
    best = np.argsort(-sims)[:k]
    return [ex[i] for i in best if sims[i] >= floor]
