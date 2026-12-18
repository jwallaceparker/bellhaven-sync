"""SQLite store for proposals and decisions. This is what makes re-runs safe.

Every proposal gets a key: a hash of its kind and the exact writes it would make
(ignoring note text, which carries a date). On each run:
  - a key already approved or rejected is never proposed again
  - a key still pending is refreshed with the latest evidence
  - a pending key that the new run no longer produces is marked "stale"
    (the CRM changed, so the proposal no longer applies)
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone

from . import config

DB_PATH = config.ROOT / "bellhaven.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    key         TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    location    TEXT,
    payload     TEXT NOT NULL,          -- the full proposal as JSON
    status      TEXT NOT NULL,          -- pending, approved, rejected, failed, stale
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    decided_at  TEXT,
    result      TEXT                    -- what the API returned, or the error
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ran_at      TEXT NOT NULL,
    summary     TEXT NOT NULL           -- JSON counts plus the in-sync list
);
"""

DECIDED = ("approved", "rejected")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def connect():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def proposal_key(p):
    ops = [{k: ({f: v for f, v in val.items() if f != "note"} if k == "fields" else val)
            for k, val in op.items()} for op in p["ops"]]
    raw = json.dumps({"kind": p["kind"], "ops": ops}, sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def sync(proposals, in_sync):
    """Record one pipeline run. Returns counts."""
    db = connect()
    t = now()
    counts = {"new": 0, "still_pending": 0, "already_decided": 0, "stale": 0}
    seen = set()
    for p in proposals:
        key = proposal_key(p)
        seen.add(key)
        row = db.execute("SELECT status FROM proposals WHERE key = ?", (key,)).fetchone()
        if row is None:
            db.execute("INSERT INTO proposals (key, kind, title, location, payload, status, first_seen, last_seen) "
                       "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                       (key, p["kind"], p["title"], p.get("location"), json.dumps(p), t, t))
            counts["new"] += 1
        elif row["status"] in DECIDED:
            db.execute("UPDATE proposals SET last_seen = ? WHERE key = ?", (t, key))
            counts["already_decided"] += 1
        else:  # pending, failed or stale: show it again with fresh evidence
            db.execute("UPDATE proposals SET payload = ?, title = ?, status = 'pending', last_seen = ? WHERE key = ?",
                       (json.dumps(p), p["title"], t, key))
            counts["still_pending"] += 1
    for row in db.execute("SELECT key FROM proposals WHERE status = 'pending'").fetchall():
        if row["key"] not in seen:
            db.execute("UPDATE proposals SET status = 'stale', last_seen = ? WHERE key = ?", (t, row["key"]))
            counts["stale"] += 1
    db.execute("INSERT INTO runs (ran_at, summary) VALUES (?, ?)",
               (t, json.dumps({"counts": counts, "in_sync": in_sync})))
    db.commit()
    db.close()
    return counts


def by_status(status):
    db = connect()
    rows = db.execute("SELECT * FROM proposals WHERE status = ? ORDER BY first_seen, rowid", (status,)).fetchall()
    db.close()
    return [dict(r, payload=json.loads(r["payload"]), result=json.loads(r["result"]) if r["result"] else None)
            for r in rows]


def decided():
    db = connect()
    rows = db.execute("SELECT * FROM proposals WHERE status IN ('approved','rejected','failed') "
                      "ORDER BY decided_at DESC").fetchall()
    db.close()
    return [dict(r, payload=json.loads(r["payload"]), result=json.loads(r["result"]) if r["result"] else None)
            for r in rows]


def get(key):
    db = connect()
    r = db.execute("SELECT * FROM proposals WHERE key = ?", (key,)).fetchone()
    db.close()
    return dict(r, payload=json.loads(r["payload"])) if r else None


def decide(key, status, result=None):
    db = connect()
    db.execute("UPDATE proposals SET status = ?, decided_at = ?, result = ? WHERE key = ?",
               (status, now(), json.dumps(result) if result is not None else None, key))
    db.commit()
    db.close()


def last_run():
    db = connect()
    r = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    db.close()
    return dict(r, summary=json.loads(r["summary"])) if r else None


def get_result(key):
    db = connect()
    r = db.execute("SELECT result FROM proposals WHERE key = ?", (key,)).fetchone()
    db.close()
    return json.loads(r["result"]) if r and r["result"] else []
