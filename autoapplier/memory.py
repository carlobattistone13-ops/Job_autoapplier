"""Memory of discarded postings, so later runs never spend time or credit on them again.

A posting is remembered when it is discarded:
  filter  the free title/location/description rules rejected it
  score   the model scored it below min_score
  user    you marked it Not interested / Rejected (tracker or `mark`)

It is recognised later by company + title (+ location for filter discards), so it stays discarded
even when the careers site republishes it under a new id. Rules:
  - filter discards count only while the filters in config.yaml are unchanged (change them and
    those postings are checked again);
  - score discards count while min_score is above their score;
  - your own discards always count.
`python -m autoapplier forget` clears the memory.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from .db import DB, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS discarded (
    key TEXT PRIMARY KEY,
    kind TEXT,            -- filter | score | user
    reason TEXT, company TEXT, title TEXT, location TEXT,
    filters TEXT,         -- hash of the filter settings (filter discards)
    score INTEGER,        -- the score (score discards)
    at TEXT
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""
FILTER_KEYS = ("level", "title_include", "title_exclude", "field_exclude", "field_rescue", "locations",
               "countries", "allow_remote", "allow_unknown_location", "description_exclude")
REMEMBERED = "remembered: "   # prefix of jobs.prefilter for postings skipped thanks to the memory


def setup(db: DB):
    db.c.executescript(SCHEMA)


def enabled(cfg: dict) -> bool:
    return (cfg.get("crawl") or {}).get("remember_discarded", True)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\((?:m|f|w|d|x|h|all genders?)(?:\s*/\s*(?:m|f|w|d|x|h))*\)", " ", s)  # (m/f/d)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def _place(location: str) -> str:
    return _norm((location or "").split(";")[0].split("|")[0].split(",")[0])


def key(company: str, title: str, location: str | None = None) -> str:
    k = f"{_norm(company)}|{_norm(title)}"
    return k if location is None else f"{k}|{_place(location)}"


def filters_hash(prefs: dict) -> str:
    data = {k: prefs.get(k) for k in FILTER_KEYS}
    return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:12]


def remember(db: DB, company: str, title: str, location: str, kind: str, reason: str,
             prefs: dict | None = None, score: int | None = None):
    k = key(company, title, location if kind == "filter" else None)
    db.c.execute("INSERT OR REPLACE INTO discarded (key, kind, reason, company, title, location, filters,"
                 " score, at) VALUES (?,?,?,?,?,?,?,?,?)",
                 (k, kind, (reason or "")[:200], company, title, location,
                  filters_hash(prefs) if kind == "filter" and prefs is not None else None, score, now()))


def forget_job(db: DB, company: str, title: str, kinds=("user", "score")):
    """Un-discard a title (e.g. you set it back from Not interested to New)."""
    db.c.execute(f"DELETE FROM discarded WHERE key=? AND kind IN ({','.join('?' * len(kinds))})",
                 (key(company, title), *kinds))


def lookup(db: DB, company: str, title: str, location: str, prefs: dict) -> str | None:
    """Why this posting was discarded before, if that still holds; else None."""
    r = db.c.execute("SELECT * FROM discarded WHERE key=? AND kind IN ('user','score')",
                     (key(company, title),)).fetchone()
    if r is not None:
        if r["kind"] == "user":
            return f"you marked it {r['reason']}"
        if r["score"] is not None and r["score"] < prefs.get("min_score", 70):
            return f"scored {r['score']} before"
    r = db.c.execute("SELECT * FROM discarded WHERE key=? AND kind='filter'",
                     (key(company, title, location),)).fetchone()
    if r is not None and r["filters"] == filters_hash(prefs):
        return f"filtered out before ({r['reason']})"
    return None


def counts(db: DB) -> dict:
    return {r["kind"]: r["n"] for r in db.c.execute("SELECT kind, COUNT(*) n FROM discarded GROUP BY kind")}


def forget(db: DB, kinds: list[str]) -> int:
    n = db.c.execute(f"DELETE FROM discarded WHERE kind IN ({','.join('?' * len(kinds))})", kinds).rowcount
    # postings skipped thanks to the memory are looked at again by the next `match`
    db.c.execute("UPDATE jobs SET prefilter=NULL WHERE prefilter LIKE ? AND score IS NULL", (REMEMBERED + "%",))
    db.commit()
    return n


def filters_changed(db: DB, prefs: dict) -> bool:
    """True once after the filter settings change (and records the new ones)."""
    h = filters_hash(prefs)
    r = db.c.execute("SELECT v FROM meta WHERE k='filters'").fetchone()
    db.c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('filters', ?)", (h,))
    return r is not None and r["v"] != h


def on_status(db: DB, uid: str, status: str):
    """Keep the memory in step with a status you set (tracker or `mark`)."""
    r = db.c.execute("SELECT company, title, location FROM jobs WHERE uid=?", (uid,)).fetchone()
    if r is None:
        return
    if status in ("skipped", "rejected"):
        label = {"skipped": "Not interested", "rejected": "Rejected"}[status]
        remember(db, r["company"], r["title"], r["location"] or "", "user", label)
    else:
        forget_job(db, r["company"], r["title"], kinds=("user",))


def backfill(db: DB, prefs: dict) -> int:
    """Once per database: remember what earlier versions already discarded."""
    if db.c.execute("SELECT 1 FROM meta WHERE k='backfilled'").fetchone():
        return 0
    n = 0
    min_score = prefs.get("min_score", 70)
    for r in db.c.execute("SELECT company, title, location, prefilter, score, status FROM jobs").fetchall():
        if r["status"] in ("skipped", "rejected"):
            remember(db, r["company"], r["title"], r["location"] or "", "user",
                     {"skipped": "Not interested", "rejected": "Rejected"}[r["status"]])
        elif r["score"] is not None and r["score"] < min_score:
            remember(db, r["company"], r["title"], r["location"] or "", "score", "", score=r["score"])
        elif r["score"] is None and r["prefilter"] and r["prefilter"] != "pass" \
                and not r["prefilter"].startswith(REMEMBERED):
            remember(db, r["company"], r["title"], r["location"] or "", "filter", r["prefilter"], prefs)
        else:
            continue
        n += 1
    db.c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('backfilled', ?)", (now(),))
    db.c.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('filters', ?)", (filters_hash(prefs),))
    db.commit()
    return n
