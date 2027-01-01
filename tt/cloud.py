"""Keep what cannot be downloaded again (trades, skips, scans, watchlist, capital, chat) in an outside Postgres
database, so a free server whose disk is wiped on every restart gets it all back.

SQLite stays the working database. Triggers note every changed row in `cloud_outbox`, in the same transaction
as the change; `save_now` sends the noted rows. A fresh server loads everything back before it does any work.

The outside copy is the authority. It carries a revision number, and a save only goes through when this server
has seen the latest revision. During a deploy the old and the new server run side by side for a moment: the one
that is behind is refused, loads the newer copy, and never overwrites it.

Turned on by TT_DATABASE_URL (a Postgres connection link). Nothing here runs without it.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid

from . import backup, config, store

log = logging.getLogger("tt.cloud")

# table -> SQL for the row's key, with {r} standing for NEW / OLD / the table name
TABLES = {
    "calls": "CAST({r}.id AS TEXT)", "call_events": "CAST({r}.id AS TEXT)", "scans": "CAST({r}.id AS TEXT)",
    "chat": "CAST({r}.id AS TEXT)", "watchlist": "{r}.symbol", "kv": "{r}.key",
    "corp_actions": "{r}.symbol || '|' || {r}.ex_date || '|' || {r}.subject",
}
# only these settings are yours; the rest of kv is a cache that the server rebuilds
KV_FILTER = "({r}.key IN ('capital', 'strategy_choice') OR {r}.key LIKE 'ca_synced:%')"
RECHECK_AFTER_S = 360      # one look at the revision after a start, when the old server of a deploy is gone
POLL_S = 15


class Conflict(RuntimeError):
    """Another running copy of the app saved something this copy has not seen."""


class Unavailable(RuntimeError):
    """The database could not be used. The message is safe to show: it never contains the link."""


def _plain_reason(e: Exception) -> str:
    """Our own words for a database error: the original text can contain the host and user name."""
    s = str(e).lower()
    if "password authentication" in s or "authentication failed" in s:
        return "the database refused the password in TT_DATABASE_URL"
    if "translate host" in s or "getaddrinfo" in s or "name or service" in s or "resolve host" in s:
        return "the database address in TT_DATABASE_URL was not found"
    if "timeout" in s or "timed out" in s:
        return "the database did not answer in time"
    if "quota" in s or "exceeded" in s or "disk full" in s:
        return "the database's free limit is used up"
    if "does not exist" in s:
        return "the database named in TT_DATABASE_URL does not exist"
    return f"the database connection failed ({type(e).__name__})"


class Remote:
    """The Postgres side: every row is stored as JSON, so new columns need no change there."""

    def __init__(self, url: str):
        self.url = url

    def _run(self, fn):
        try:
            import psycopg
        except ImportError:
            raise Unavailable("the database driver is not installed (pip install -r requirements.txt)") from None
        try:
            # no prepared statements: Neon's pooled links do not keep them between transactions
            with psycopg.connect(self.url, connect_timeout=15, prepare_threshold=None) as cx:
                return fn(cx)
        except psycopg.Error as e:
            raise Unavailable(_plain_reason(e)) from None

    def head(self) -> tuple[str, int]:
        """(database id, revision); creates the two tables on first use."""
        def fn(cx):
            cx.execute("CREATE TABLE IF NOT EXISTS tt_meta (id INT PRIMARY KEY, uid TEXT, rev BIGINT, saved_at TIMESTAMPTZ)")
            cx.execute("CREATE TABLE IF NOT EXISTS tt_rows (tbl TEXT, key TEXT, data TEXT, PRIMARY KEY (tbl, key))")
            cx.execute("CREATE TABLE IF NOT EXISTS tt_backups (id BIGSERIAL PRIMARY KEY, kind TEXT, made_at TEXT, "
                       "version TEXT, counts TEXT, sha TEXT, data BYTEA)")
            cx.execute("INSERT INTO tt_meta VALUES (1, %s, 0, now()) ON CONFLICT (id) DO NOTHING", (uuid.uuid4().hex,))
            return tuple(cx.execute("SELECT uid, rev FROM tt_meta WHERE id = 1").fetchone())
        return self._run(fn)

    def load(self) -> tuple[str, int, list[tuple[str, str]]]:
        def fn(cx):
            cx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")   # one consistent picture
            uid, rev = cx.execute("SELECT uid, rev FROM tt_meta WHERE id = 1").fetchone()
            return uid, rev, cx.execute("SELECT tbl, data FROM tt_rows").fetchall()
        return self._run(fn)

    def apply(self, uid: str, rev: int, upserts: list[tuple[str, str, str]], deletes: list[tuple[str, str]]) -> int:
        """All or nothing. Raises Conflict when the revision is no longer `rev`."""
        def fn(cx):
            cur = cx.cursor()
            cur.execute("UPDATE tt_meta SET rev = rev + 1, saved_at = now() WHERE id = 1 AND uid = %s AND rev = %s", (uid, rev))
            if cur.rowcount != 1:
                raise Conflict()
            if upserts:
                cur.executemany("INSERT INTO tt_rows VALUES (%s, %s, %s) "
                                "ON CONFLICT (tbl, key) DO UPDATE SET data = EXCLUDED.data", upserts)
            if deletes:
                cur.executemany("DELETE FROM tt_rows WHERE tbl = %s AND key = %s", deletes)
            return rev + 1
        return self._run(fn)

    def backups(self) -> list[dict]:
        """Newest first, without their contents."""
        def fn(cx):
            rows = cx.execute("SELECT id, kind, made_at, version, counts FROM tt_backups ORDER BY id DESC").fetchall()
            return [{"id": r[0], "kind": r[1], "made_at": r[2], "version": r[3], **json.loads(r[4])} for r in rows]
        return self._run(fn)

    def read_backup(self, bid: int) -> dict | None:
        r = self._run(lambda cx: cx.execute("SELECT data, sha FROM tt_backups WHERE id = %s", (bid,)).fetchone())
        return backup.unpack(bytes(r[0]), r[1]) if r else None

    def make_backup(self, kind: str, version: str) -> bool:
        """Copy what is saved now. In one step: store it, read it back, and only then drop the oldest of its kind."""
        def fn(cx):
            doc = backup.from_saved_rows(cx.execute("SELECT tbl, data FROM tt_rows ORDER BY tbl, key").fetchall())
            if backup.is_empty(doc):
                return False
            blob, sha = backup.pack(doc)
            bid = cx.execute("INSERT INTO tt_backups (kind, made_at, version, counts, sha, data) VALUES (%s,%s,%s,%s,%s,%s) "
                             "RETURNING id", (kind, doc["made_at"], version, json.dumps(backup.counts(doc)), sha, blob)).fetchone()[0]
            back = cx.execute("SELECT data FROM tt_backups WHERE id = %s", (bid,)).fetchone()[0]
            if backup.unpack(bytes(back), sha) != doc:
                raise Unavailable("the new backup could not be read back")   # undoes this step: the old ones stay
            cx.execute("DELETE FROM tt_backups WHERE kind = %s AND id NOT IN "
                       "(SELECT id FROM tt_backups WHERE kind = %s ORDER BY id DESC LIMIT %s)", (kind, kind, backup.KEEP))
            return True
        return self._run(fn)


_lock = threading.RLock()          # one save or load at a time
_remote: Remote | None = None
_state: dict = {"ready": False, "error": None, "saved_at": None, "recheck_at": None,
                "backups": [], "backup_error": None, "backup_after": 0.0}
_waiting: dict = {"doc": None}     # a backup to put back as soon as the running job reaches a safe point


def enabled() -> bool:
    return bool(config.DATABASE_URL)


def ready() -> bool:
    return _state["ready"]


def pending() -> int:
    return store.q1("SELECT COUNT(*) n FROM cloud_outbox")["n"] if _remote else 0


def status() -> dict:
    return {"enabled": enabled(), "ready": ready(), "pending": pending(), "error": _state["error"],
            "saved_at": _state["saved_at"], "wiped_on_restart": config.DISK_IS_WIPED}


# ---------------------------------------------------------------- noting changes
def _install_triggers() -> None:
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS cloud_outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, tbl TEXT, key TEXT)")
        for t, key in TABLES.items():
            for op, r in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                when = f"WHEN {KV_FILTER.format(r=r)}" if t == "kv" else ""
                c.execute(f"CREATE TRIGGER IF NOT EXISTS cloud_{t}_{op.lower()} AFTER {op} ON {t} {when} BEGIN "
                          f"INSERT INTO cloud_outbox (tbl, key) VALUES ('{t}', {key.format(r=r)}); END")


def _where(t: str) -> str:
    return f" WHERE {KV_FILTER.format(r=t)}" if t == "kv" else ""


def _note_everything() -> None:
    with store.tx() as c:
        for t, key in TABLES.items():
            c.execute(f"INSERT INTO cloud_outbox (tbl, key) SELECT '{t}', {key.format(r=t)} FROM {t}{_where(t)}")


# ---------------------------------------------------------------- loading and saving
def _replace_local(rows: list[tuple[str, str]], uid: str, rev: int) -> None:
    """Make the local tables equal to the outside copy, in one transaction."""
    by_table: dict[str, list[dict]] = {t: [] for t in TABLES}
    for t, data in rows:
        if t in by_table:
            by_table[t].append(json.loads(data))
    with store.tx() as c:
        old = {t: [dict(r) for r in c.execute(f"SELECT * FROM {t}{_where(t)}")] for t in TABLES}
        if any(old[t] for t in ("calls", "scans", "watchlist", "chat")):   # never discard silently
            path = config.DATA_DIR / f"replaced-{store.now_ist():%Y%m%d-%H%M%S}.json"
            path.write_text(json.dumps(old, default=str), encoding="utf8")
            log.warning("The outside copy is newer; this server's previous rows are kept in %s", path)
        for t, items in by_table.items():
            c.execute(f"DELETE FROM {t}{_where(t)}")
            have = [r[1] for r in c.execute(f"PRAGMA table_info({t})")]
            for item in items:
                cols = [k for k in have if k in item]
                c.execute(f"INSERT OR REPLACE INTO {t} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          [item[k] for k in cols])
        c.execute("DELETE FROM cloud_outbox")      # the triggers noted the load itself
        store.kv_set("cloud_rev", [uid, rev])
        choice = store.kv_get("strategy_choice")   # the strategy you picked wins over the built-in one
        if choice:
            store.kv_set("active_strategy", choice)


def ensure_ready() -> None:
    """Load the outside copy if this server is not in step with it. Raises Unavailable: the caller must then
    stop, because work done without your saved trades would be wrong."""
    if not enabled() or _state["ready"]:
        return
    if _remote is None:
        start_local()
    with _lock:
        if _state["ready"]:
            return
        try:
            uid, rev = _remote.head()
            if rev:
                _backup_before_update()
            seen = store.kv_get("cloud_rev")
            if rev == 0:                        # a new, empty database: send it what we have
                store.kv_set("cloud_rev", [uid, 0])
                _note_everything()
            elif seen != [uid, rev]:
                uid, rev, rows = _remote.load()
                _replace_local(rows, uid, rev)
                log.info("Loaded %d saved rows (revision %d)", len(rows), rev)
            _state.update(ready=True, error=None)
        except Unavailable as e:
            _state["error"] = str(e)
            raise


def save_now() -> bool:
    """Send every noted change. True when nothing is left to send. Raises Conflict or Unavailable."""
    if not enabled():
        return True
    with _lock:
        ensure_ready()
        with store.tx() as c:                   # holds writers off, so the rows belong together
            noted = c.execute("SELECT seq, tbl, key FROM cloud_outbox ORDER BY seq").fetchall()
            if not noted:
                return True
            upserts, deletes = [], []
            for t, key in dict.fromkeys((r["tbl"], r["key"]) for r in noted):
                row = c.execute(f"SELECT * FROM {t} WHERE {TABLES[t].format(r=t)} = ?", (key,)).fetchone()
                if row:
                    upserts.append((t, key, json.dumps(dict(row)).replace("\\u0000", "")))   # Postgres has no NUL
                else:
                    deletes.append((t, key))
        uid, rev = store.kv_get("cloud_rev")
        try:
            new = _remote.apply(uid, rev, upserts, deletes)
        except Conflict:
            _state.update(ready=False, error="another copy of the app saved newer entries; loading them")
            raise
        except Unavailable as e:
            _state["error"] = str(e)
            raise
        with store.tx() as c:
            c.execute("DELETE FROM cloud_outbox WHERE seq <= ?", (noted[-1]["seq"],))
            store.kv_set("cloud_rev", [uid, new])
        _state.update(error=None, saved_at=store.now_ist().isoformat())
        return True


# ---------------------------------------------------------------- backups
def _backup(kind: str) -> bool:
    try:
        made = _remote.make_backup(kind, config.VERSION)
        _state.update(backups=_remote.backups(), backup_error=None)
        if made:
            log.info("Backup made (%s)", kind)
        return made
    except Exception as e:
        _state["backup_error"] = str(e) if isinstance(e, Unavailable) else f"the backup failed ({type(e).__name__})"
        raise


def _backup_before_update() -> None:
    """The first start of a newly pushed version: copy everything before this version touches it."""
    _state["backups"] = _remote.backups()
    last = next((b for b in _state["backups"] if b["kind"] == "update"), None)
    if config.VERSION and (not last or last["version"] != config.VERSION):
        try:
            _backup("update")
        except Exception as e:     # shown on the Data page; the saved trades themselves are fine, so carry on
            log.warning("backup before the update failed: %s", type(e).__name__)


def weekly_due() -> bool:
    """Answered from memory, so that asking every few seconds does not keep the free database awake."""
    last = next((b["made_at"] for b in _state["backups"] if b["kind"] == "weekly"), None)
    slot = backup.last_weekly_slot(store.now_ist())
    return _state["ready"] and time.time() >= _state["backup_after"] and (
        last is None or store.datetime.fromisoformat(last) < slot)


def weekly_backup() -> bool:
    with _lock:
        _state["backup_after"] = time.time() + 3600      # if it fails, or there is nothing to copy yet: in an hour
        save_now()
        return _backup("weekly")


def restore(doc: dict) -> None:
    """Put a checked backup back. What is there now is backed up first, so this can be undone."""
    with _lock:
        if enabled():
            ensure_ready()
            save_now()
            _backup("restore")
        else:
            folder = config.DATA_DIR / "backups"
            folder.mkdir(exist_ok=True)
            (folder / f"before-restore-{store.now_ist():%Y%m%d-%H%M%S}.json").write_text(json.dumps(backup.current()), encoding="utf8")
        backup.put_back(doc)
        if enabled():
            save_now()


def restore_later(doc: dict) -> None:
    _waiting["doc"] = doc


def restore_waiting() -> bool:
    return _waiting["doc"] is not None


def restore_if_waiting() -> bool:
    if not restore_waiting():
        return False
    restore(_waiting["doc"])
    _waiting["doc"] = None
    return True


def _recheck() -> None:
    with _lock:
        if _state["ready"] and list(_remote.head()) != store.kv_get("cloud_rev"):
            _state["ready"] = False


# ---------------------------------------------------------------- running it
def start_local() -> None:
    global _remote
    m = re.search(r"postgres(?:ql)?://[^\s'\"]+", config.DATABASE_URL)   # also accepts Neon's "psql '...'" form
    _install_triggers()
    _remote = Remote(m.group(0) if m else "postgresql://invalid.invalid/none")


def _loop(busy) -> None:
    wait = POLL_S
    while True:
        time.sleep(wait)
        try:
            if _state["recheck_at"] and time.time() >= _state["recheck_at"]:
                _recheck()
                _state["recheck_at"] = None
            if not _state["ready"]:
                if busy():           # never swap the tables under a running job; it reloads when it ends
                    continue
                ensure_ready()
            if pending():            # no change, no connection: the free database can sleep
                save_now()
            if weekly_due() and not busy():
                weekly_backup()
            wait = POLL_S
        except Conflict:
            wait = POLL_S
        except Exception as e:
            if not isinstance(e, Unavailable):
                log.exception("saving to the outside database failed")
            wait = min(wait * 2, 300)


def start(busy) -> None:
    """Load the saved entries (one try now, more in the background) and keep saving changes."""
    if not enabled():
        return
    start_local()
    try:
        ensure_ready()
    except Unavailable as e:
        log.warning("Saved entries not loaded yet: %s", e)
    _state["recheck_at"] = time.time() + RECHECK_AFTER_S
    threading.Thread(target=_loop, args=(busy,), daemon=True).start()


def stop() -> None:
    """Last save when the server shuts down."""
    if _remote and _state["ready"]:
        try:
            save_now()
        except Exception as e:
            log.warning("last save on shutdown failed: %s", type(e).__name__)
