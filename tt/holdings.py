"""Shares you already hold that were not bought on a signal (calls.origin = 'holding').

A stop worked out from an old buy price says nothing when the stock has halved since, so the levels are measured
from the close on the day you add it. Every evening the holding then gets one plain answer (`assess`):

  ADD    the active strategy's buy signal fired on it: the only moment the rules buy more
  HOLD   uptrend: above its 200-day average, with the 50-day above the 200-day
  WATCH  in between, or listed too recently to have a 200-day average
  WEAK   downtrend: don't average; sell at the stop or book into a rise

Why no averaging in a downtrend: scripts/study_averaging.py measures it on the NSE history.
"""
from __future__ import annotations

import json
import math
from datetime import date, timedelta

from . import store, tradeplan
from .config import (BUY_ZONE_ATR, DEFAULT_CAPITAL, MAX_POSITION_PCT, MIN_MEDIAN_TURNOVER_CR, MIN_PRICE,
                     NEAR_52W_HIGH, RISK_PER_TRADE, STOP_ATR)
from .market import compute_indicators, load_panel

MAX_LINES = 100


def _rs(v: float) -> str:
    return f"Rs {v:,.2f}"


# ---------------------------------------------------------------- the pasted list
def parse(text: str) -> list[dict]:
    """One holding per line: SYMBOL SHARES AVERAGE-PRICE, then optionally the buy date (2026-12-28) or, for a
    stock that is not on NSE, today's price."""
    out, seen = [], {}
    for n, line in enumerate((text or "").splitlines(), 1):
        line = line.replace('"', "").replace("₹", "").strip()
        if not line:
            continue
        parts = line.split() if len(line.split()) > 1 else [x for x in line.split(",") if x.strip()]

        def bad(why):
            return ValueError(f"Line {n} ({line[:40]}): {why}")
        if not 3 <= len(parts) <= 4:
            raise bad("write the stock, the number of shares and your average price, like  TCS 10 3100.50")
        sym = parts[0].strip().upper()
        try:
            qty, price = (float(x.replace(",", "")) for x in parts[1:3])
        except ValueError:
            raise bad("the shares and the price must be numbers") from None
        if not (qty > 0 and qty == int(qty)):
            raise bad("the number of shares must be a whole number")
        if not (math.isfinite(price) and price > 0):
            raise bad("the average price must be more than 0")
        row = {"symbol": sym, "qty": int(qty), "price": price, "date": None, "last": None}
        if len(parts) == 4:
            try:
                row["date"] = date.fromisoformat(parts[3]).isoformat()
            except ValueError:
                try:
                    row["last"] = float(parts[3].replace(",", ""))
                except ValueError:
                    row["last"] = -1.0
                if not (math.isfinite(row["last"]) and row["last"] > 0):
                    raise bad("the last part must be the buy date (2026-12-28) or today's price") from None
        if sym in seen:
            raise bad(f"{sym} is already on line {seen[sym]}")
        seen[sym] = n
        out.append(row)
    if not out:
        raise ValueError("Write at least one holding.")
    if len(out) > MAX_LINES:
        raise ValueError(f"At most {MAX_LINES} holdings at once.")
    return out


def add_many(text: str) -> list[dict]:
    """Save the list: all of it, or nothing when a line is wrong. Sending it again updates shares and averages."""
    from . import tracker
    rows = parse(text)
    known = {r["symbol"] for r in rows if store.q1("SELECT 1 FROM prices WHERE symbol=? LIMIT 1", (r["symbol"],))}
    missing = [r["symbol"] for r in rows if r["symbol"] not in known and r["last"] is None]
    if missing:
        raise ValueError(f"Not found in NSE data: {', '.join(missing)}. Check the spelling. If it trades only on BSE, "
                         "add today's price at the end of the line; the app then records it without buy or sell levels.")
    # the slow part once for all of them, and before the database is locked for writing
    new = [r["symbol"] for r in rows if r["symbol"] in known and not r["date"]]
    panel = None
    if new:
        newest = store.q1("SELECT MAX(date) d FROM prices")["d"]
        panel = load_panel(symbols=new, start=(date.fromisoformat(newest) - timedelta(days=560)).isoformat())
        compute_indicators(panel)
    out = []
    with store.tx():
        for r in rows:
            sym = r["symbol"]
            old = store.q1("SELECT * FROM calls WHERE symbol=? AND status='open' AND mode='live' ORDER BY id DESC LIMIT 1", (sym,))
            if old and old["origin"] == "holding":
                status = _update(old, r)
                cid = old["id"]
            elif old:
                status, cid = "tracked", old["id"]
            elif r["date"] and sym in known:
                try:
                    cid = tracker.add_own(sym, r["price"], r["qty"], r["date"])["id"]
                except ValueError as e:
                    raise ValueError(f"{sym}: {e}") from None
                status = "trade"
            else:
                cid, status = _add(r, sym in known, panel), "added"
            out.append({"id": cid, "symbol": sym, "status": status})
    return out


def _add(r: dict, on_nse: bool, panel) -> int:
    from . import tracker
    sym, qty, price = r["symbol"], r["qty"], r["price"]
    last = store.q1("SELECT date, close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 1", (sym,)) if on_nse else None
    plan = plan_for(sym, qty, price, last, r["last"], panel)
    today = store.now_ist().date().isoformat()
    day = last["date"] if last else today
    with store.tx() as c:
        cid = c.execute("""INSERT INTO calls (created_at, signal_date, symbol, name, strategy, status, mode, plan, stop, qty,
                           qty_open, entry_price, entry_date, highest, last_date, last_price, notes, origin)
                           VALUES (?,?,?,?,?,'open','live',?,?,?,?,?,?,?,?,?,'','holding')""",
                        (store.now_ist().isoformat(), day, sym, plan["name"], plan["strategy"], json.dumps(plan, default=str),
                         plan["stop"], qty, qty, round(price, 4), today, plan["signal_close"], day,
                         last["close"] if last else r["last"])).lastrowid
        tracker.event(cid, today, "fill", f"You added this holding: {qty} shares at an average of {_rs(price)}", price, qty)
        if plan.get("stop"):
            tracker.event(cid, today, "plan", f"Levels from the close of {day} ({_rs(plan['signal_close'])}): stop "
                          f"Rs {plan['stop']}, T1 Rs {plan['target1']}, T2 Rs {plan['target2']}.")
    return cid


def _update(old: dict, r: dict) -> str:
    from . import tracker
    kw = {}
    if r["qty"] != old["qty_open"]:
        kw.update(qty=(old["qty"] or 0) - (old["qty_open"] or 0) + r["qty"], qty_open=r["qty"])
    if abs(r["price"] - (old["entry_price"] or 0)) > 0.005:
        kw["entry_price"] = round(r["price"], 4)
    if r["last"] and r["last"] != old["last_price"] and json.loads(old["plan"]).get("no_data"):
        kw.update(last_price=r["last"], last_date=store.now_ist().date().isoformat())
    if not kw:
        return "unchanged"
    tracker._upd(old["id"], **kw)
    tracker.event(old["id"], store.now_ist().date().isoformat(), "fill",
                  f"Updated from your list: {r['qty']} shares at an average of {_rs(r['price'])}", r["price"], r["qty"])
    return "updated"


def plan_for(sym: str, qty: int, price: float, last: dict | None, typed: float | None, panel=None) -> dict:
    """Levels measured from the latest close with the strategy's formula. No NSE history: no levels."""
    from . import signals, tracker
    from .strategies import BY_KEY
    capital = store.kv_get("capital") or DEFAULT_CAPITAL
    plan, why = None, f"{sym} has no price in NSE data, so the app cannot work out levels or follow it."
    if last:
        if panel is not None and str(panel.dates[-1].date()) != last["date"]:   # it did not trade on the latest day
            panel = None
        try:
            plan = tracker._own_plan(sym, last["close"], qty, (date.fromisoformat(last["date"]) + timedelta(days=1)).isoformat(), panel)
        except ValueError:
            why = f"{sym} has too little NSE price history to work out levels."
    if plan is None:
        key = signals.active_strategy()[0]
        now = last["close"] if last else typed
        return {"symbol": sym, "name": sym, "strategy": key, "strategy_name": BY_KEY[key].name, "holding": True, "no_data": True,
                "no_data_reason": why, "signal_close": now, "stop": None, "target1": None, "target2": None,
                "position": {"qty": qty, "value": round(qty * now, 2), "capital": capital}}
    stop, close = plan["stop"], plan["signal_close"]
    plan["stop_reason"] = (f"You held this before the app followed it, so its levels are measured from the close of "
                           f"{plan['data_date']} ({_rs(close)}), not from your average of {_rs(price)}: stop {STOP_ATR}x ATR(14) "
                           "below it. These levels are not backtested for stocks bought without the app's signal.")
    plan["if_down"] = [f"Sell if it trades at or below the stop, Rs {stop}. The stop is never moved down.",
                       "Don't average in a downtrend. Buy more only on a day the app's own buy signal fires on it.",
                       f"Never more than {MAX_POSITION_PCT:.0%} of your capital in one stock."]
    plan["if_up"] = [x.replace("your entry price (breakeven)", f"{_rs(min(price, close))}") for x in plan["if_up"]]
    plan.update(holding=True)
    return plan


def base_price(call: dict, plan: dict) -> float:
    """Where the stop goes once Target 1 is booked: your buy price, or for a holding that was already below it, the
    price its levels were measured from (a stop above the market would be no stop)."""
    entry = call["entry_price"]
    return min(entry, plan["signal_close"]) if call.get("origin") == "holding" and plan.get("signal_close") else entry


# ---------------------------------------------------------------- the evening answer
def assess(p, sym: str, call: dict, plan: dict, regime: str | None) -> dict:
    """p: a panel with indicators that holds this stock. Uses its last session."""
    from . import signals
    from .strategies import BY_KEY, signals as strat_signals
    r = signals._row(p, sym)
    c, a, s20, s50, s200, hi = (r[k] for k in ("close", "atr", "sma20", "sma50", "sma200", "hi252"))
    capital = store.kv_get("capital") or DEFAULT_CAPITAL
    strat = BY_KEY[signals.active_strategy()[0]]
    fired = False
    if not strat.monthly and "sector" not in strat.filters:     # those two rank against the whole market
        fired = bool(strat_signals(strat, p)[0][sym].iloc[-1])
    room = math.floor((MAX_POSITION_PCT * capital - (call["qty_open"] or 0) * c) / c)
    traded = r["med_turnover"]
    trend = None if s200 is None or s50 is None else "up" if c > s200 and s50 > s200 else "down" if c < s200 and s50 < s200 else "mixed"
    signal = "the app's buy signal (" + strat.name + ")"

    if c < MIN_PRICE:
        add = f"Don't average. Under {_rs(MIN_PRICE)} a share: the tested rules never buy stocks this cheap."
    elif traded is not None and traded < MIN_MEDIAN_TURNOVER_CR:
        add = (f"Don't average. Only about Rs {traded:.1f} crore trades a day; the tested rules need "
               f"Rs {MIN_MEDIAN_TURNOVER_CR:.0f} crore, so that you can get out when you want to.")
    elif trend is None:
        add = "Don't average yet. It has traded for too short a time to have a 200-day average."
    elif room <= 0:
        add = f"Don't add. It is already {MAX_POSITION_PCT:.0%} of your capital or more, the most for one stock."
    elif trend == "down":
        add = (f"Don't average now. Look again once it closes above its 200-day average ({_rs(s200)} today) and its "
               "50-day average is back above that.")
    elif trend == "mixed":
        add = f"Not yet. It needs to close above {_rs(max(s50, s200))} with its 50-day average above its 200-day average first."
    elif hi and c < NEAR_52W_HIGH * hi:
        add = f"Not yet. It needs to be within {1 - NEAR_52W_HIGH:.0%} of its 52-week high, so above about {_rs(NEAR_52W_HIGH * hi)}."
    else:
        add = f"Only on {signal}: a short dip to around its 20-day average, {_rs(s20)} today. The app tells you that evening."

    out = {"date": str(p.dates[-1].date()), "close": round(c, 2), "trend": trend, "sma200": tradeplan.r2(s200), "average_ok": False, "add": add}
    if fired and room > 0 and a and regime != "OFF" and not call["averaged"]:
        limit = tradeplan.tick(c + BUY_ZONE_ATR / 2 * a)
        n = min(room, call["qty"], math.floor(capital * RISK_PER_TRADE / (STOP_ATR * a)))
        if n > 0:
            return {**out, "verdict": "ADD", "average_ok": True, "max_add": n, "limit": limit,
                    "title": f"You may buy up to {n} more at {_rs(limit)} or lower",
                    "detail": f"{signal[0].upper() + signal[1:]} fired on it, and it is in an uptrend. One time only.",
                    "add": f"Allowed now: up to {n} more shares at {_rs(limit)} or lower, one time."}
    if trend == "up":
        return {**out, "verdict": "HOLD", "title": "Hold", "detail": "It is in an uptrend: above its 200-day average, with the 50-day above the 200-day."}
    if trend == "down":
        return {**out, "verdict": "WEAK", "title": "Don't average",
                "detail": f"It is in a downtrend: {abs(c / s200 - 1):.0%} below its 200-day average. The app would not buy it today."}
    return {**out, "verdict": "WATCH", "title": "Wait and watch",
            "detail": "It has traded for too short a time to judge its trend." if trend is None else
                      "The trend is not clear: price and averages disagree."}
