from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    uid TEXT PRIMARY KEY,
    source TEXT, company TEXT, external_id TEXT,
    title TEXT, url TEXT, location TEXT, description TEXT, posted TEXT,
    remote INTEGER, extra TEXT,
    first_seen TEXT, last_seen TEXT, active INTEGER DEFAULT 1,
    prefilter TEXT,              -- 'pass' or reason it was rejected
    score INTEGER, recommendation TEXT, analysis TEXT, scored_at TEXT,
    letter_path TEXT,
    status TEXT DEFAULT 'new'    -- new | shortlisted | applied | interview | offer | rejected | skipped
);
CREATE INDEX IF NOT EXISTS ix_company ON jobs(company);
CREATE INDEX IF NOT EXISTS ix_score ON jobs(score);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.c = sqlite3.connect(str(path))
        self.c.row_factory = sqlite3.Row
        self.c.executescript(SCHEMA)
        # columns added later: keep databases from earlier versions working
        have = {r[1] for r in self.c.execute("PRAGMA table_info(jobs)")}
        for col, typ in (("applied_on", "TEXT"), ("notes", "TEXT"), ("status_changed", "TEXT"),
                         ("seen_at", "TEXT")):
            if col not in have:
                self.c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
        self.c.commit()

    def upsert(self, j: Job) -> bool:
        """Insert or refresh a job. Returns True if it is new."""
        t = now()
        cur = self.c.execute("SELECT uid, description FROM jobs WHERE uid=?", (j.uid,)).fetchone()
        remote = None if j.remote is None else int(bool(j.remote))
        if cur is None:
            self.c.execute(
                "INSERT INTO jobs (uid, source, company, external_id, title, url, location, "
                "description, posted, remote, extra, first_seen, last_seen, active) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                (j.uid, j.source, j.company, j.external_id, j.title, j.url, j.location,
                 j.description, j.posted, remote, json.dumps(j.extra), t, t))
            return True
        self.c.execute(
            "UPDATE jobs SET title=?, url=?, location=?, posted=?, remote=COALESCE(?, remote), "
            "description=CASE WHEN ?<>'' THEN ? ELSE description END, extra=?, last_seen=?, active=1 "
            "WHERE uid=?",
            (j.title, j.url, j.location, j.posted, remote, j.description, j.description,
             json.dumps(j.extra), t, j.uid))
        return False

    def deactivate_missing(self, company: str, seen: set[str]):
        rows = self.c.execute("SELECT uid FROM jobs WHERE company=? AND active=1", (company,))
        gone = [r["uid"] for r in rows if r["uid"] not in seen]
        self.c.executemany("UPDATE jobs SET active=0 WHERE uid=?", [(u,) for u in gone])
        return len(gone)

    def to_job(self, r: sqlite3.Row) -> Job:
        return Job(source=r["source"], company=r["company"], external_id=r["external_id"],
                   title=r["title"], url=r["url"], location=r["location"] or "",
                   description=r["description"] or "", posted=r["posted"] or "",
                   remote=None if r["remote"] is None else bool(r["remote"]),
                   extra=json.loads(r["extra"] or "{}"))

    def rows(self, where: str = "1=1", params: tuple = (), order: str = "score DESC") -> list:
        return self.c.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY {order}", params).fetchall()

    def set(self, uid: str, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        self.c.execute(f"UPDATE jobs SET {cols} WHERE uid=?", (*fields.values(), uid))

    def save_job(self, j: Job):
        self.set(j.uid, title=j.title, url=j.url, location=j.location, description=j.description,
                 posted=j.posted, remote=None if j.remote is None else int(bool(j.remote)),
                 extra=json.dumps(j.extra))

    def commit(self):
        self.c.commit()
