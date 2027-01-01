"""Ready-made NSE price history (seed/history.zip), so a wiped server downloads only the newer days.

The file holds the same verified rows that data_sync stored on the local copy, packed as whole numbers.
Make a new one with:  python scripts/export_history.py
"""
from __future__ import annotations

import json
import logging
import zipfile
from pathlib import Path

import numpy as np

from . import store
from .config import SEED_DIR

log = logging.getLogger("tt.history")
PATH = SEED_DIR / "history.zip"
STOCKS_PER_PART = 100
# column -> units per rupee / share (NSE publishes two decimals for prices, turnover and delivery %)
COLS = {"open": 100, "high": 100, "low": 100, "close": 100, "prev_close": 100, "volume": 1, "turnover_lacs": 100,
        "trades": 1, "deliv_qty": 1, "deliv_per": 100}
NONE = -(2 ** 62)
ENOUGH_SESSIONS = 200      # the rules need a 200-day average


def enough() -> bool:
    """Does this server have enough price history to work with? False on an empty disk or after a setup that stopped half way."""
    return store.q1("SELECT COUNT(*) n FROM sync_log WHERE kind='bhav' AND status='ok'")["n"] >= ENOUGH_SESSIONS


def _bytes(a: np.ndarray) -> bytes:
    return a.astype("<i8").view("u1").reshape(-1, 8).T.tobytes()   # similar bytes together: packs far smaller


def _ints(b: bytes) -> np.ndarray:
    return np.frombuffer(b, "u1").reshape(8, -1).T.copy().view("<i8").ravel()


def _guess(c: dict, k: str) -> np.ndarray:
    """What a column usually equals, from columns already known. Only the difference is stored."""
    close = c["close"]
    if k == "close":
        return np.zeros_like(close)
    if k in ("open", "high", "low"):
        return close
    if k == "prev_close":
        return np.concatenate([[0], close[:-1]])
    if k == "turnover_lacs":      # (typical price x volume) in lakh rupees, in hundredths
        return np.round((c["open"] + c["high"] + c["low"] + close) / 4 * c["volume"] / 1e5).astype("int64")
    if k == "deliv_per":
        return np.round(1e4 * np.where(c["deliv_qty"] == NONE, 0, c["deliv_qty"]) / np.maximum(c["volume"], 1)).astype("int64")
    return np.zeros_like(close)


ORDER = ["close", "open", "high", "low", "prev_close", "volume", "turnover_lacs", "trades", "deliv_qty", "deliv_per"]


def export(path: Path, start: str) -> dict:
    """Pack every row from `start` on. Every value must survive the round trip exactly."""
    q = store.conn().execute
    dates = [r[0] for r in q("SELECT DISTINCT date FROM prices WHERE date >= ? ORDER BY date", (start,))]
    pos = {d: i for i, d in enumerate(dates)}
    symbols = [r[0] for r in q("SELECT DISTINCT symbol FROM prices WHERE date >= ? ORDER BY symbol", (start,))]
    parts = [symbols[i:i + STOCKS_PER_PART] for i in range(0, len(symbols), STOCKS_PER_PART)]
    n = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as z:
        for k, syms in enumerate(parts):
            rows = q(f"SELECT symbol, date, series, {','.join(COLS)} FROM prices WHERE date >= ? AND symbol IN "
                     f"({','.join('?' * len(syms))}) ORDER BY symbol, date", (start, *syms)).fetchall()
            n += len(rows)
            c = {}
            for name, mult in COLS.items():
                v = [r[name] for r in rows]
                c[name] = np.array([NONE if x is None else round(x * mult) for x in v], "int64")
                if any(x is not None and i / mult != x for x, i in zip(v, c[name].tolist())):
                    raise ValueError(f"{name} has more decimals than expected in part {k}")
            idx = {s: i for i, s in enumerate(syms)}
            series = sorted({r["series"] for r in rows})
            z.writestr(f"{k:03d}/head.json", json.dumps({"symbols": syms, "series": series}))
            z.writestr(f"{k:03d}/symbol", _bytes(np.diff([idx[r["symbol"]] for r in rows], prepend=0)))
            z.writestr(f"{k:03d}/date", _bytes(np.diff([pos[r["date"]] for r in rows], prepend=0)))
            z.writestr(f"{k:03d}/series", _bytes(np.array([series.index(r["series"]) for r in rows], "int64")))
            for name in ORDER:
                v = np.where(c[name] == NONE, NONE, c[name] - _guess(c, name))
                if name == "close":
                    v = np.diff(v, prepend=0)
                z.writestr(f"{k:03d}/{name}", _bytes(v))
        tables = {"sync_log": "WHERE date >= ?", "index_prices": "WHERE date >= ?", "universe": "", "corp_actions": ""}
        for t, where in tables.items():
            cur = q(f"SELECT * FROM {t} {where}", (start,) if where else ())
            z.writestr(f"{t}.json", json.dumps([list(r) for r in cur]))
        kv = q("SELECT key, value, updated_at FROM kv WHERE key = 'universe_meta' OR key LIKE 'ca_synced:%'")
        z.writestr("kv.json", json.dumps([list(r) for r in kv]))
        z.writestr("meta.json", json.dumps({"from": start, "to": dates[-1], "dates": dates, "rows": n, "parts": len(parts),
                                            "made_at": store.now_ist().isoformat()}))
    return {"rows": n, "stocks": len(symbols), "from": start, "to": dates[-1]}


def _part_rows(z: zipfile.ZipFile, k: int, dates: list[str]) -> list[tuple]:
    head = json.loads(z.read(f"{k:03d}/head.json"))
    sym = np.cumsum(_ints(z.read(f"{k:03d}/symbol"))).tolist()
    day = np.cumsum(_ints(z.read(f"{k:03d}/date"))).tolist()
    ser = _ints(z.read(f"{k:03d}/series")).tolist()
    c: dict[str, np.ndarray] = {}
    for name in ORDER:
        v = _ints(z.read(f"{k:03d}/{name}"))
        if name == "close":
            c[name] = np.cumsum(v)
        else:
            c[name] = np.where(v == NONE, NONE, v + _guess(c, name))
    cols = [[None if x == NONE else x / mult for x in c[name].tolist()] for name, mult in COLS.items()]
    return list(zip([head["symbols"][i] for i in sym], [dates[i] for i in day], [head["series"][i] for i in ser], *cols))


def load(progress=None, path: Path | None = None) -> str | None:
    """Fill an empty database from the file. Returns the last day it holds, or None if it was not needed."""
    path = path or PATH
    if not path.exists() or enough():
        return None
    with zipfile.ZipFile(path) as z:
        meta = json.loads(z.read("meta.json"))
        for k in range(meta["parts"]):
            rows = _part_rows(z, k, meta["dates"])
            with store.tx() as c:
                c.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            if progress:
                progress(k + 1, meta["parts"])
        have_actions = store.q1("SELECT 1 FROM kv WHERE key LIKE 'ca_synced:%' LIMIT 1")   # newer ones came back from the database
        with store.tx() as c:    # sync_log last, in one step: it is what says "these days are loaded"
            def fill(t, rows):
                if rows:
                    c.executemany(f"INSERT OR REPLACE INTO {t} VALUES ({','.join('?' * len(rows[0]))})", rows)
            fill("index_prices", json.loads(z.read("index_prices.json")))
            fill("universe", json.loads(z.read("universe.json")))
            kv = json.loads(z.read("kv.json"))
            if have_actions:
                kv = [r for r in kv if not r[0].startswith("ca_synced:")]
            else:
                fill("corp_actions", json.loads(z.read("corp_actions.json")))
            fill("kv", kv)
            fill("sync_log", json.loads(z.read("sync_log.json")))
    store.checkpoint()
    log.info("Loaded saved price history %s to %s (%d rows)", meta["from"], meta["to"], meta["rows"])
    return meta["to"]
