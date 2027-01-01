"""Backups of everything you entered: what is in one, when they are made, and putting one back.

With an outside database (tt/cloud.py) the server makes them by itself and keeps them there:
  - "update": when a new version of the app starts, before it reads or changes anything;
  - "weekly": Friday night, after the evening scan (or at the next start, if the server was off);
  - "restore": just before a backup is put back, so a restore can be undone.
The newest KEEP of each kind stay. The oldest goes only once a new one is stored and has been read back correctly.

A backup can also be downloaded as a file and put back from it, with or without an outside database.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timedelta

from . import store

KEEP = 3
FORMAT = "trade-tracker-backup"
WEEKLY_DAY, WEEKLY_HOUR = 4, 21          # Friday 21:00 IST: the evening scan starts at 18:45
# what cannot be downloaded again. Market data is left out: NSE has it.
TABLES = ("calls", "call_events", "scans", "chat", "watchlist", "kv")
SETTINGS = ("capital", "strategy_choice")
KINDS = ("update", "weekly", "restore")


def last_weekly_slot(now: datetime) -> datetime:
    """The most recent Friday 21:00 that has passed."""
    slot = (now - timedelta(days=(now.weekday() - WEEKLY_DAY) % 7)).replace(hour=WEEKLY_HOUR, minute=0, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=7)


def document(rows: dict[str, list[dict]]) -> dict:
    return {"format": FORMAT, "made_at": store.now_ist().isoformat(timespec="seconds"), "tables": rows}


def from_saved_rows(saved: list[tuple[str, str]]) -> dict:
    """A backup from (table, row as JSON) pairs, as tt/cloud.py stores them."""
    rows: dict[str, list[dict]] = {t: [] for t in TABLES}
    for t, data in saved:
        item = json.loads(data) if t in rows else None
        if item and (t != "kv" or item.get("key") in SETTINGS):
            rows[t].append(item)
    return document(rows)


def current() -> dict:
    """A backup of what this server holds right now."""
    with store.tx() as c:   # one consistent picture
        return document({t: [dict(r) for r in c.execute(f"SELECT * FROM {t}{_where(t)}")] for t in TABLES})


def counts(doc: dict) -> dict:
    t = doc["tables"]
    return {"trades": len(t.get("calls", [])), "skips": sum(1 for c in t.get("calls", []) if c.get("skip_reason")),
            "watchlist": len(t.get("watchlist", [])), "scans": len(t.get("scans", []))}


def is_empty(doc: dict) -> bool:
    return not any(doc["tables"].get(t) for t in TABLES if t != "kv")


def pack(doc: dict) -> tuple[bytes, str]:
    raw = json.dumps(doc).encode("utf8")
    return gzip.compress(raw), hashlib.sha256(raw).hexdigest()


def unpack(blob: bytes, sha: str | None = None) -> dict:
    raw = gzip.decompress(blob)
    if sha and hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("this backup is damaged")
    return check(json.loads(raw))


def check(doc) -> dict:
    """Refuse anything that is not one of our backups, before it gets near the saved trades."""
    bad = ValueError("This is not a Trade Tracker backup file.")
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("tables"), dict):
        raise bad
    for t, rows in doc["tables"].items():
        if t not in TABLES or not isinstance(rows, list):
            raise bad
        key = {"watchlist": "symbol", "kv": "key"}.get(t, "id")
        for r in rows:
            if (not isinstance(r, dict) or r.get(key) is None or (t == "kv" and r["key"] not in SETTINGS)
                    or any(isinstance(v, (dict, list)) for v in r.values())):
                raise bad
        if len({r[key] for r in rows}) != len(rows):
            raise bad
    if is_empty(doc):
        raise ValueError("This backup has no trades, scans or watchlist in it.")
    return doc


def _where(t: str) -> str:
    return f" WHERE key IN ({','.join(repr(k) for k in SETTINGS)})" if t == "kv" else ""


def put_back(doc: dict) -> None:
    """Make this server's entries equal to the backup, all of it or nothing. Tables the backup does not have stay."""
    with store.tx() as c:
        for t, rows in doc["tables"].items():
            c.execute(f"DELETE FROM {t}{_where(t)}")
            have = [r[1] for r in c.execute(f"PRAGMA table_info({t})")]
            for r in rows:
                cols = [k for k in have if k in r]
                c.execute(f"INSERT INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [r[k] for k in cols])
        if store.kv_get("strategy_choice"):
            store.kv_set("active_strategy", store.kv_get("strategy_choice"))
