"""Saved entries survive a wiped disk (tt/cloud.py) and the packed price history loads exactly (tt/history.py).

Runs against an in-memory stand-in for the outside database. To run the same tests on a real, EMPTY, throwaway
Postgres as well, set TT_TEST_DATABASE_URL to it (its tt_ tables are dropped by every test).
"""
import json
import os
import threading
import uuid
from datetime import datetime

import pytest
import test_api as market   # the synthetic market; also points TT_DATA_DIR at a temp folder before tt is imported
from fastapi.testclient import TestClient

from tt import app as appmod
from tt import backup, cloud, config, corp_actions, data_sync, history, signals, store, tracker

REAL = os.environ.get("TT_TEST_DATABASE_URL")


class Memory:
    """Same contract as cloud.Remote."""

    def __init__(self):
        self.uid, self.rev, self.rows, self.down = uuid.uuid4().hex, 0, {}, False
        self.kept, self.n = [], 0

    def _up(self):
        if self.down:
            raise cloud.Unavailable("the database did not answer in time")

    def head(self):
        self._up()
        return self.uid, self.rev

    def load(self):
        self._up()
        return self.uid, self.rev, [(t, d) for (t, _), d in self.rows.items()]

    def apply(self, uid, rev, upserts, deletes):
        self._up()
        if (uid, rev) != (self.uid, self.rev):
            raise cloud.Conflict()
        self.rows.update({(t, k): d for t, k, d in upserts})
        for k in deletes:
            self.rows.pop(tuple(k), None)
        self.rev += 1
        return self.rev

    def backups(self):
        self._up()
        return [{k: v for k, v in b.items() if k != "blob"} for b in reversed(self.kept)]

    def read_backup(self, bid):
        return next((backup.unpack(*b["blob"]) for b in self.kept if b["id"] == bid), None)

    def make_backup(self, kind, version):
        self._up()
        doc = backup.from_saved_rows([(t, d) for (t, _), d in self.rows.items()])
        if backup.is_empty(doc):
            return False
        self.n += 1
        self.kept.append({"id": self.n, "kind": kind, "version": version, "made_at": doc["made_at"],
                          **backup.counts(doc), "blob": backup.pack(doc)})
        for b in [b for b in self.kept if b["kind"] == kind][:-backup.KEEP]:
            self.kept.remove(b)
        return True


class Server:
    """One running copy of the app with its own disk."""

    def __init__(self, mp, remote, path):
        self.mp, self.path, self.local = mp, path, threading.local()
        self.state = {"ready": False, "error": None, "saved_at": None, "recheck_at": None,
                      "backups": [], "backup_error": None, "backup_after": 0.0}
        self.remote = remote
        self.use()
        cloud._install_triggers()

    def use(self):
        self.mp.setattr(store, "DB_PATH", self.path)
        self.mp.setattr(store, "_local", self.local)
        self.mp.setattr(cloud, "_state", self.state)
        self.mp.setattr(cloud, "_remote", self.remote)
        return self


@pytest.fixture(params=["memory"] + (["postgres"] if REAL else []))
def boot(request, monkeypatch, tmp_path):
    """boot() starts a server with an empty disk, all of them sharing one outside database."""
    if request.param == "postgres":
        remote = cloud.Remote(REAL)
        remote._run(lambda cx: cx.execute("DROP TABLE IF EXISTS tt_rows, tt_meta, tt_backups"))
    else:
        remote = Memory()
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql://stand-in")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    n = iter(range(99))
    return lambda: Server(monkeypatch, remote, tmp_path / f"disk{next(n)}.db")


def add_call(sym="MCX", **kw):
    row = {"symbol": sym, "signal_date": "2026-12-24", "status": "planned", "mode": "paper", "plan": '{"stop": 1}', **kw}
    with store.tx() as c:
        cid = c.execute(f"INSERT INTO calls ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values())).lastrowid
    tracker.event(cid, "2026-12-24", "plan", "naïve ₹ plan")
    return cid


def everything():
    return {t: store.q(f"SELECT * FROM {t}{cloud._where(t)} ORDER BY 1") for t in cloud.TABLES}


def test_entries_survive_a_wiped_disk(boot):
    boot()
    add_call("AXISBANK", status="cancelled", skip_reason="Price too high")
    gone = add_call("TYPO", origin="own", status="open")
    store.kv_set("capital", 250000)
    store.kv_set("strategy_choice", "S3")
    store.kv_set("surveillance", {"cache": True})            # a cache: not yours, not sent
    with store.tx() as c:
        c.execute("INSERT INTO watchlist VALUES ('TCS','2026-12-24','manual','')")
        c.execute("INSERT INTO scans (data_date, run_at, status, result) VALUES ('2026-12-24','x','pick','{}')")
        c.execute("INSERT INTO corp_actions VALUES ('TCS','2026-12-01','Bonus 1:1',0.5,'u','x')")
        c.execute("INSERT INTO chat (at, role, text) VALUES ('x','user','hi')")
    assert cloud.save_now() and cloud.pending() == 0
    tracker._upd(1, whatif='{"status": "open", "pnl": 12.5}')   # later changes and removals are followed too
    tracker.remove_own(gone)
    assert cloud.pending() > 0 and cloud.save_now()
    want = everything()

    boot()                                                    # the free server restarted: an empty disk
    assert not store.q("SELECT 1 FROM calls")
    cloud.ensure_ready()
    assert everything() == want and cloud.ready() and cloud.pending() == 0
    assert [c["symbol"] for c in store.q("SELECT symbol FROM calls")] == ["AXISBANK"]
    assert store.q1("SELECT skip_reason FROM calls")["skip_reason"] == "Price too high"
    assert store.kv_get("active_strategy") == "S3" and store.kv_get("surveillance") is None
    assert add_call("NEXT") > 1                               # ids carry on, none is reused


def test_server_that_is_behind_never_overwrites(boot):
    old = boot()
    add_call("FIRST")
    cloud.save_now()
    new = boot()                                              # a deploy: both run for a moment
    cloud.ensure_ready()
    old.use()
    add_call("SKIPPED_ON_OLD", status="cancelled", skip_reason="why not")
    cloud.save_now()
    new.use()
    add_call("LOST_RACE")
    with pytest.raises(cloud.Conflict):
        cloud.save_now()
    assert not cloud.ready()
    cloud.ensure_ready()                                      # loads what the old server saved
    assert [c["symbol"] for c in store.q("SELECT symbol FROM calls ORDER BY id")] == ["FIRST", "SKIPPED_ON_OLD"]
    kept = list(config.DATA_DIR.glob("replaced-*.json"))      # and its own unsaved row is kept in a file
    assert len(kept) == 1 and "LOST_RACE" in kept[0].read_text(encoding="utf8")
    add_call("NOW_FINE")
    assert cloud.save_now()
    old.use()                                                 # the look a few minutes after a start finds it
    cloud._recheck()
    assert not cloud.ready()


def test_database_down_keeps_changes_and_sends_them_later(boot):
    s = boot()
    cloud.ensure_ready()
    add_call("A")
    real, s.remote = s.remote, Memory()
    s.remote.down = True
    s.use()
    with pytest.raises(cloud.Unavailable):
        cloud.save_now()
    assert cloud.pending() == 2 and cloud.status()["error"]
    s.remote = real
    s.use()
    assert cloud.save_now() and cloud.pending() == 0 and cloud.status()["error"] is None


def test_same_disk_restart_sends_what_was_left(boot):
    s = boot()
    add_call("A")
    cloud.save_now()
    add_call("B")                                             # stopped before this was sent
    s.state.update(ready=False)
    cloud.ensure_ready()
    assert store.q1("SELECT COUNT(*) n FROM calls")["n"] == 2 and cloud.pending() == 2   # not replaced
    assert cloud.save_now()


def test_error_text_never_shows_the_link(monkeypatch):
    remote = cloud.Remote("postgresql://me:s3cret@127.0.0.1:1/db")
    pytest.importorskip("psycopg")
    with pytest.raises(cloud.Unavailable) as e:
        remote.head()
    assert not any(x in str(e.value) for x in ("s3cret", "me:", "127.0.0.1")) and e.value.__cause__ is None
    monkeypatch.setattr(cloud, "_remote", None)
    monkeypatch.setattr(cloud, "_install_triggers", lambda: None)
    monkeypatch.setattr(config, "DATABASE_URL", "psql 'postgresql://u:p@h/db?sslmode=require'")   # pasted as Neon shows it
    cloud.start_local()
    assert cloud._remote.url == "postgresql://u:p@h/db?sslmode=require"


def test_page_says_saved_only_when_it_is(boot, monkeypatch):
    s = boot()
    web = TestClient(appmod.app)
    r = web.post("/api/settings", json={"capital": 300000})
    assert r.status_code == 503 and "still loading" in r.json()["detail"] and store.kv_get("capital") is None
    cloud.ensure_ready()
    assert web.post("/api/settings", json={"capital": 300000}).status_code == 200
    assert cloud.pending() == 0 and web.get("/api/status").json()["saving"]["ready"] is True
    boot()
    cloud.ensure_ready()
    assert store.kv_get("capital") == 300000
    store.kv_set("capital", 1)
    cloud.save_now()                                          # the other server moved on
    s.use()
    assert web.post("/api/settings", json={"capital": 400000}).status_code == 409


def test_restart_after_the_scan_does_not_scan_again(boot, monkeypatch):
    """Saved trades first; then the history; nothing replayed when the day's scan is already saved."""
    ran = []
    monkeypatch.setattr(appmod, "JOB", {"log": [], "progress": None})
    monkeypatch.setattr(signals, "expected_data_date", lambda *a: market.END)
    monkeypatch.setattr(signals, "missed_sessions", lambda upto: [])
    monkeypatch.setattr(history, "load", lambda progress=None: ran.append("history") or (None if not store.q("SELECT 1 FROM calls") else "x"))
    monkeypatch.setattr(data_sync, "sync_universe", lambda: 0)
    monkeypatch.setattr(data_sync, "sync_range", lambda a, b, **k: {"ok": 0})
    monkeypatch.setattr(corp_actions, "sync_all", lambda **k: {})
    monkeypatch.setattr(tracker, "update_all", lambda **k: ran.append("update") or {})
    monkeypatch.setattr(signals, "run_scan", lambda **k: ran.append("scan") or {"status": "no_trade", "message": ""})
    boot()
    add_call("KEPT")
    with store.tx() as c:
        c.execute("INSERT INTO scans (data_date, run_at, status, result) VALUES (?,'x','no_trade','{}')", (market.END.isoformat(),))
    cloud.save_now()
    s = boot()
    assert appmod.bootstrap_job()["status"] == "loaded" and ran == ["history"]
    assert appmod.JOB["progress"]["pct"] == 100 and store.q1("SELECT symbol FROM calls")["symbol"] == "KEPT"
    # and with the database down nothing is rebuilt from nothing
    s = boot()
    s.remote = Memory()
    s.remote.down = True
    s.use()
    with pytest.raises(cloud.Unavailable):
        appmod.daily_pipeline()
    assert ran == ["history"]


# ---------------------------------------------------------------- price history that ships with the app
def test_history_file_round_trip(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATABASE_URL", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(store, "_local", threading.local())
    monkeypatch.setattr(history, "STOCKS_PER_PART", 2)
    market._seed()
    with store.tx() as c:
        c.execute("UPDATE prices SET volume=round(volume), trades=round(trades), deliv_qty=round(deliv_qty)")
        c.execute("UPDATE prices SET deliv_qty=NULL, deliv_per=NULL, series='BE' WHERE symbol='BBB' AND date > '2026-06-01'")
        c.execute("INSERT INTO corp_actions VALUES ('AAA','2026-05-04','Bonus 1:1',0.5,'u','x')")
    store.kv_set("ca_synced:AAA", "2026-10-30")
    tables = ("prices", "index_prices", "sync_log", "universe", "corp_actions")
    want = {t: sorted(map(json.dumps, store.q(f"SELECT * FROM {t}"))) for t in tables}
    info = history.export(tmp_path / "h.zip", "2000-01-01")
    assert info["rows"] == len(want["prices"]) and info["stocks"] == len(market.SYMS)

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "b.db")
    monkeypatch.setattr(store, "_local", threading.local())
    seen = []
    assert history.load(progress=lambda a, b: seen.append((a, b)), path=tmp_path / "h.zip") == market.END.isoformat()
    assert {t: sorted(map(json.dumps, store.q(f"SELECT * FROM {t}"))) for t in tables} == want
    assert seen[-1] == (3, 3) and store.kv_get("ca_synced:AAA") == "2026-10-30"
    assert history.load(path=tmp_path / "h.zip") is None      # a server with data keeps its own


def test_shipped_history_file_is_usable():
    import zipfile
    with zipfile.ZipFile(history.PATH) as z:
        meta = json.loads(z.read("meta.json"))
        rows = history._part_rows(z, 0, meta["dates"])
    assert meta["rows"] > 500_000 and len(meta["dates"]) > 350
    assert all(r[5] <= min(r[3], r[6]) + 1e-9 and r[4] >= max(r[3], r[6]) - 1e-9 for r in rows[:5000])   # low <= open, close <= high


def test_setup_repeats_until_the_history_is_there(boot, monkeypatch, tmp_path):
    """A setup that stopped half way must not be followed by the evening job on a nearly empty disk."""
    boot()
    cloud.ensure_ready()
    assert appmod.update_job()[0] == "bootstrap"
    with store.tx() as c:
        c.executemany("INSERT INTO sync_log (kind, date, status) VALUES ('bhav', ?, 'ok')", [(f"d{i}",) for i in range(199)])
    assert appmod.update_job()[0] == "bootstrap"
    with store.tx() as c:
        c.execute("INSERT INTO sync_log (kind, date, status) VALUES ('bhav', 'd199', 'ok')")
    assert appmod.update_job()[0] == "daily"

    boot()                                                    # a damaged file: NSE is used instead
    (tmp_path / "bad.zip").write_bytes(b"not a zip")
    monkeypatch.setattr(history, "PATH", tmp_path / "bad.zip")
    monkeypatch.setattr(appmod, "JOB", {"log": [], "progress": None})
    asked = []
    monkeypatch.setattr(data_sync, "sync_all", lambda **k: asked.append(1) or {})
    monkeypatch.setattr(appmod, "daily_pipeline", lambda first_start=False: {"status": "ok"})
    assert appmod.bootstrap_job() == {"status": "ok"} and asked
    assert any("could not be used" in x for x in appmod.JOB["log"])


# ---------------------------------------------------------------- backups
def at(monkeypatch, text):
    now = datetime.fromisoformat(text).replace(tzinfo=config.IST)
    monkeypatch.setattr(store, "now_ist", lambda: now)


def kinds():
    return [(b["kind"], b["made_at"][:10]) for b in cloud._state["backups"]]


def test_friday_night():
    f = lambda s: backup.last_weekly_slot(datetime.fromisoformat(s)).isoformat()  # noqa: E731
    assert f("2027-01-01T20:59") == "2026-12-25T21:00:00"      # Friday, before 21:00
    assert f("2027-01-01T21:00") == f("2027-01-03T10:00") == f("2027-01-08T20:00") == "2027-01-01T21:00:00"


def test_weekly_backups_keep_the_newest_three(boot, monkeypatch):
    at(monkeypatch, "2027-01-01T22:00")
    s = boot()
    assert not cloud.weekly_due()                              # not before the saved trades are loaded
    cloud.ensure_ready()
    assert cloud.weekly_due() and not cloud.weekly_backup() and not cloud.weekly_due()   # nothing to copy: no empty backup
    add_call("WEEK1")
    for n, day in enumerate(("2027-01-01", "2027-01-08", "2027-01-15", "2027-01-22"), 1):
        at(monkeypatch, f"{day}T20:30")
        assert n == 1 or not cloud.weekly_due()
        at(monkeypatch, f"{day}T21:05")
        s.state["backup_after"] = 0
        assert cloud.weekly_due() and cloud.weekly_backup() and not cloud.weekly_due()
        s.state["backup_after"] = 0
        assert not cloud.weekly_due()                          # once a week
        add_call(f"WEEK{n + 1}")
    assert kinds() == [("weekly", "2027-01-22"), ("weekly", "2027-01-15"), ("weekly", "2027-01-08")]
    oldest = cloud._remote.read_backup(cloud._state["backups"][-1]["id"])
    assert [c["symbol"] for c in oldest["tables"]["calls"]] == ["WEEK1", "WEEK2"]
    # the server was off on Friday night: the next start makes it
    at(monkeypatch, "2027-01-31T10:00")
    boot()
    cloud.ensure_ready()
    assert cloud.weekly_due()


def test_failed_backup_removes_nothing(boot, monkeypatch):
    at(monkeypatch, "2027-01-01T22:00")
    boot()
    add_call("A")
    cloud.save_now()
    for _ in range(3):
        assert cloud._backup("weekly")
    before = cloud._remote.backups()
    if isinstance(cloud._remote, Memory):
        monkeypatch.setattr(cloud._remote, "down", True)
        with pytest.raises(cloud.Unavailable):
            cloud._backup("weekly")
        monkeypatch.setattr(cloud._remote, "down", False)
    else:
        with monkeypatch.context() as m:                       # stored, but reads back differently
            m.setattr(backup, "unpack", lambda blob, sha=None: {"format": "x"})
            with pytest.raises(cloud.Unavailable):
                cloud._backup("weekly")
    assert cloud._state["backup_error"] and cloud._remote.backups() == before
    assert cloud._backup("weekly") and cloud._state["backup_error"] is None


def test_backup_before_each_pushed_version(boot, monkeypatch):
    monkeypatch.setattr(config, "VERSION", "aaaaaaa")
    boot()
    add_call("OLD")
    cloud.save_now()
    boot()
    cloud.ensure_ready()
    assert [b["version"] for b in cloud._state["backups"]] == ["aaaaaaa"]
    boot()
    cloud.ensure_ready()                                       # a plain restart of the same version: no new one
    assert len(cloud._state["backups"]) == 1
    for v in ("b", "c", "d"):
        monkeypatch.setattr(config, "VERSION", v)
        boot()
        cloud.ensure_ready()
    assert [b["version"] for b in cloud._state["backups"]] == ["d", "c", "b"]
    # a backup that fails must not stop the app from loading the saved trades
    monkeypatch.setattr(config, "VERSION", "e")
    boot()
    monkeypatch.setattr(cloud._remote, "make_backup", lambda *a: 1 / 0)
    cloud.ensure_ready()
    assert cloud.ready() and store.q1("SELECT symbol FROM calls")["symbol"] == "OLD" and cloud._state["backup_error"]


def test_restore_and_undo(boot, monkeypatch):
    boot()
    cloud.ensure_ready()
    web = TestClient(appmod.app)
    add_call("AXISBANK", status="cancelled", skip_reason="Price too high")
    store.kv_set("capital", 111111)
    with store.tx() as c:
        c.execute("INSERT INTO corp_actions VALUES ('TCS','2026-12-01','Bonus 1:1',0.5,'u','x')")
    cloud.save_now()
    cloud._backup("weekly")
    bid = cloud._state["backups"][0]["id"]
    good = everything()
    with store.tx() as c:                                      # a bad update spoils the data
        c.execute("DELETE FROM calls")
    add_call("WRONG")
    store.kv_set("capital", 5)
    cloud.save_now()
    r = web.post(f"/api/backups/{bid}/restore")
    assert r.status_code == 200 and r.json()["status"] == "restored" and r.json()["skips"] == 1, r.text
    assert everything() == good and cloud.pending() == 0
    boot()                                                     # the database has it as well, not just this server
    cloud.ensure_ready()
    assert everything() == good
    listed = web.get("/api/backups").json()
    assert [b["kind"] for b in listed["items"]] == ["restore", "weekly"] and listed["keep"] == 3
    assert web.post(f"/api/backups/{listed['items'][0]['id']}/restore").status_code == 200   # undo
    assert [c["symbol"] for c in store.q("SELECT symbol FROM calls")] == ["WRONG"] and store.kv_get("capital") == 5
    assert web.get("/api/backups/999999").status_code == 404 and web.post("/api/backups/999999/restore").status_code == 404


def test_file_backup_round_trip_and_bad_files(boot):
    boot()
    cloud.ensure_ready()
    web = TestClient(appmod.app)
    add_call("MCX", origin="own", status="open")
    r = web.get("/api/backups/current")
    assert "attachment" in r.headers["content-disposition"]
    doc, before = r.json(), everything()
    for bad in ({}, {"format": "x"}, {**doc, "tables": {"prices": []}}, {**doc, "tables": {"calls": [{"symbol": "no id"}]}},
                {**doc, "tables": {"kv": [{"key": "cloud_rev", "value": "1"}]}}, {**doc, "tables": {}},
                {**doc, "tables": {"calls": [{"id": 1}, {"id": 1}]}}, {**doc, "tables": {"calls": [{"id": 1, "plan": {"a": 1}}]}}):
        assert web.post("/api/backups/restore", json=bad).status_code == 400, bad
    assert everything() == before
    tracker.remove_own(1)
    assert web.post("/api/backups/restore", json=doc).json()["trades"] == 1 and everything() == before


def test_restore_waits_for_a_safe_point_in_a_running_job(boot, monkeypatch):
    boot()
    cloud.ensure_ready()
    web = TestClient(appmod.app)
    add_call("GOOD")
    doc = web.get("/api/backups/current").json()
    tracker._upd(1, symbol="SPOILED")
    done = []
    monkeypatch.setattr(appmod, "JOB", {"log": [], "progress": None})
    monkeypatch.setattr(signals, "expected_data_date", lambda *a: market.END)
    monkeypatch.setattr(data_sync, "sync_range", lambda a, b, **k: {})
    monkeypatch.setattr(corp_actions, "sync_all", lambda **k: {})
    monkeypatch.setattr(tracker, "update_all", lambda **k: {})
    monkeypatch.setattr(signals, "missed_sessions", lambda upto: [d for d in ("d1", "d2") if d not in done])

    def scan(as_of=None, **k):
        if as_of:
            done.append(as_of)
        if as_of == "d1":                                      # you press Restore while day 1 is being worked on
            assert web.post("/api/backups/restore", json=doc).json()["status"] == "waiting"
            assert store.q1("SELECT symbol FROM calls")["symbol"] == "SPOILED"
        elif as_of:
            assert store.q1("SELECT symbol FROM calls")["symbol"] == "GOOD"
        return {"status": "no_trade", "message": ""}
    monkeypatch.setattr(signals, "run_scan", scan)
    with appmod._job_lock:
        appmod.daily_pipeline()
    assert done == ["d1", "d2"] and not cloud.restore_waiting()


def test_restore_without_a_database_keeps_a_copy(boot, monkeypatch):
    boot()
    monkeypatch.setattr(config, "DATABASE_URL", "")
    web = TestClient(appmod.app)
    add_call("A")
    doc = web.get("/api/backups/current").json()
    add_call("B")
    assert web.post("/api/backups/restore", json=doc).status_code == 200
    assert store.q1("SELECT COUNT(*) n FROM calls")["n"] == 1
    kept = list((config.DATA_DIR / "backups").glob("before-restore-*.json"))
    assert len(kept) == 1 and len(json.loads(kept[0].read_text(encoding="utf8"))["tables"]["calls"]) == 2
