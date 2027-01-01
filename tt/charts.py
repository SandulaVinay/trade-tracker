"""Numbers behind the dashboard's charts. Read-only, and only from prices already stored: nothing is downloaded.

Prices are adjusted for splits and bonuses with the same double check as market.load_panel, so a split never looks like a
crash. Only the symbols asked for are read, which keeps the free server's memory free.
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta

import pandas as pd

from . import store
from .config import REGIME_INDEX, SEED_DIR

log = logging.getLogger(__name__)

MAX_SYMBOLS = 60


def _closes(symbols: list[str], days: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(adjusted closes, adjustment factors) for the last `days` sessions, one column per symbol."""
    newest = store.q1("SELECT MAX(date) d FROM prices")["d"]
    symbols = list(dict.fromkeys(symbols))[:MAX_SYMBOLS]
    if not newest or not symbols:
        return pd.DataFrame(), pd.DataFrame()
    start = (date.fromisoformat(newest) - timedelta(days=int(days * 1.55) + 12)).isoformat()
    marks = ",".join("?" * len(symbols))
    rows = store.q(f"SELECT symbol, date, close FROM prices WHERE date >= ? AND symbol IN ({marks})", (start, *symbols))
    if not rows:
        return pd.DataFrame(), pd.DataFrame()
    c = pd.DataFrame(rows).pivot_table(index="date", columns="symbol", values="close", aggfunc="last").sort_index()
    f = pd.DataFrame(1.0, index=c.index, columns=c.columns)
    for a in store.q(f"SELECT symbol, ex_date, EXP(SUM(LN(factor))) factor FROM corp_actions WHERE ex_date >= ? AND symbol IN ({marks}) "
                     "GROUP BY symbol, ex_date", (start, *symbols)):
        if a["symbol"] not in c.columns:
            continue
        k = c.index.searchsorted(a["ex_date"])
        before = c[a["symbol"]].iloc[:k].dropna()
        if k < len(c) and len(before) and pd.notna(c[a["symbol"]].iloc[k]):
            if 0.6 * a["factor"] <= c[a["symbol"]].iloc[k] / before.iloc[-1] <= 1.6 * a["factor"]:
                f.iloc[k, f.columns.get_loc(a["symbol"])] *= a["factor"]
    f = f[::-1].cumprod()[::-1].shift(-1).fillna(1.0)
    return (c * f).iloc[-days:], f.iloc[-days:]


def _list(s: pd.Series, d: int = 2) -> list:
    return [None if pd.isna(v) else round(float(v), d) for v in s]


def series(symbols: list[str], days: int = 120) -> dict:
    """Closing prices for each symbol: {dates, close: {SYMBOL: [...]}}. Symbols without prices are left out."""
    c, _ = _closes(symbols, max(5, min(days, 750)))
    return {"dates": list(c.index), "close": {s: _list(c[s]) for s in c.columns}}


def worth(c: pd.DataFrame, rows: list[dict]) -> dict:
    """What the shares held today were worth at each past close. Buy dates are often unknown, so this is not a
    record of the account: it answers "how have the stocks I own now moved?"."""
    have = [r for r in rows if r["symbol"] in c.columns and r["qty_open"]]
    out = {"left_out": sorted({r["symbol"] for r in rows} - {r["symbol"] for r in have}), "dates": [], "value": [], "cost": 0, "newly_listed": {}}
    if have:
        for r in have:      # a stock listed inside the window counts at its first price before that, so it adds no jump
            first = c[r["symbol"]].first_valid_index()
            if c.index.get_loc(first) > 5:
                out["newly_listed"][r["symbol"]] = first
        total = sum(c[r["symbol"]].ffill().bfill() * r["qty_open"] for r in have)
        out.update(dates=list(total.index), value=_list(total, 0), cost=round(sum((r["entry_price"] or 0) * r["qty_open"] for r in have), 2))
    return out


def paper_pnl(rows: list[dict], events: list[dict]) -> dict:
    """Running profit or loss of the app's own picks: money in and out so far plus the open shares at each close."""
    rows = [r for r in rows if r["entry_date"] and r["entry_price"]]
    if not rows:
        return {"dates": [], "value": []}
    first = min(r["entry_date"] for r in rows)
    sessions = store.q1("SELECT COUNT(DISTINCT date) n FROM index_prices WHERE date >= ?", (first,))["n"]
    c, f = _closes([r["symbol"] for r in rows], min(750, sessions + 5))
    if c.empty:
        return {"dates": [], "value": []}
    total = pd.Series(0.0, index=c.index)
    for r in rows:
        if r["symbol"] not in c.columns:
            continue
        cash, held = pd.Series(0.0, index=c.index), pd.Series(0.0, index=c.index)
        for e in (e for e in events if e["call_id"] == r["id"] and e["price"] and e["qty"]):
            sign = 1 if e["kind"] in ("fill", "average") else -1 if e["kind"] in ("target", "exit") else 0
            k = c.index.searchsorted(e["date"])
            if not sign or k >= len(c):
                continue
            cash.iloc[k:] -= sign * e["price"] * e["qty"]
            held.iloc[k:] += sign * e["qty"] / f[r["symbol"]].iloc[k]      # shares in today's (post-split) count
        cash.iloc[c.index.searchsorted(r["exit_date"] or r["entry_date"]):] -= r["charges"] or 0
        if r["status"] == "closed" and r["exit_date"]:
            held.iloc[c.index.searchsorted(r["exit_date"]):] = 0
        total += cash + held * c[r["symbol"]].ffill().fillna(0)
    total = total[total.index >= first]
    return {"dates": list(total.index), "value": _list(total, 0)}


def market(regime: dict, days: int = 250) -> dict:
    """The index with its 200-day average, and how many Nifty 500 stocks are in an uptrend."""
    rows = store.q("SELECT date, close FROM index_prices WHERE name=? ORDER BY date DESC LIMIT ?", (REGIME_INDEX, days + 200))[::-1]
    if not rows:
        return {"dates": [], "index": [], "average": [], "breadth": {"dates": [], "value": []}}
    s = pd.Series([r["close"] for r in rows], index=[r["date"] for r in rows])
    avg = s.rolling(200, min_periods=200).mean()
    hist = regime.get("history") or []
    return {"name": REGIME_INDEX, "dates": list(s.index[-days:]), "index": _list(s.iloc[-days:]), "average": _list(avg.iloc[-days:]),
            "breadth": {"dates": [h["date"] for h in hist], "value": [h["breadth"] for h in hist]}}


def dashboard(regime: dict, days: int = 250) -> dict:
    """Everything the Today and My trades charts need, in one call."""
    rows = store.q("SELECT id, symbol, origin, mode, status, entry_date, entry_price, qty_open, exit_date, charges FROM calls")
    is_open = [r for r in rows if r["status"] == "open"]
    mine = [r for r in is_open if r["mode"] == "live"]
    c, _ = _closes([r["symbol"] for r in mine] + [r["symbol"] for r in is_open], days)
    picks = [r for r in rows if not r["origin"]]
    events = store.q("SELECT call_id, date, kind, price, qty FROM call_events WHERE kind IN ('fill','average','target','exit') ORDER BY id")
    spark = c.iloc[-60:]
    return {"worth": worth(c, mine), "paper": paper_pnl(picks, events), "market": market(regime, days),
            "spark": {"dates": list(spark.index), "close": {s: _list(spark[s]) for s in spark.columns}}}


def _index_history() -> dict[str, float]:
    """Index closes by date: the ones shipped with the code, then the newer ones this server downloaded."""
    out: dict[str, float] = {}
    try:
        d = json.loads((SEED_DIR / "index_history.json").read_text(encoding="utf8"))
        if d.get("name") == REGIME_INDEX:
            out.update(d["close"])
    except (OSError, ValueError, KeyError):
        log.warning("seed/index_history.json could not be read; the index line uses this server's own prices only")
    out.update({r["date"]: r["close"] for r in store.q("SELECT date, close FROM index_prices WHERE name=?", (REGIME_INDEX,))})
    return out


def benchmark(dates: list[str], start_value: float) -> list:
    """The index bought on the first of `dates` with the same money, valued on each of them."""
    days = [d[:10] for d in dates]
    got = _index_history() if days else {}
    if not got:
        return []
    s = pd.Series(got).sort_index()
    at = s.reindex(sorted(set(s.index) | set(days))).ffill().loc[days]
    base = at.iloc[0]
    return [] if pd.isna(base) else _list(at / base * start_value, 0)
