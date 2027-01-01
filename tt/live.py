"""Live "can I buy / sell now?" check during market hours.

The check never predicts where the price goes next. It applies the trade plan's fixed rules to the
current price, so the decision does not depend on nerves:

  planned (not bought yet)
    price at or below the stop (or the day's low touched it)  -> SKIP: the setup failed
    price at or below the buy limit (top of the buy zone)     -> BUY, share count recalculated at this price
    price above the buy limit                                 -> WAIT with a limit order at the buy limit
  open (bought)
    price at or below the stop        -> SELL
    price at or above an unbooked target -> BOOK the target
    otherwise                          -> HOLD

The price comes from a live quote (NSE quote API, best effort) or from a price the user types,
for example "ABDL 812" in the chat. Typed prices always work, even when the live quote is refused.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time as _time
from dataclasses import dataclass
from datetime import datetime, time

import requests

from . import holdings, nse, signals, store
from .config import (LIVE_MANY_TTL_S, LIVE_PROVIDER, LIVE_QUOTE_TTL_S, LIVE_STALE_S, MAX_POSITION_PCT, RISK_PER_TRADE,
                     T1_BOOK_FRACTION)

log = logging.getLogger("tt.live")

PRE_OPEN = time(9, 0)
OPEN = time(9, 15)
CLOSE = time(15, 30)

# What the history says about waiting for a lower price (entry-rule backtest, see README "Entry rules").
WAIT_NOTE = ("Don't wait for a lower price: in 2021-26 tests, buying at the open won 53% of trades; waiting for "
             "a dip of 0.5 ATR or more cut that to 33-45% and made returns worse.")


class LiveUnavailable(Exception):
    """No live price right now (market data refused, network error, or live quotes switched off)."""


@dataclass
class Quote:
    symbol: str
    last: float
    open: float | None = None
    high: float | None = None
    low: float | None = None
    prev_close: float | None = None
    change_pct: float | None = None
    as_of: str | None = None          # exchange timestamp, IST, ISO format
    source: str = "typed"             # "nse" | "typed"
    url: str | None = None


# ---------------------------------------------------------------- market clock
def market_state(now: datetime | None = None) -> str:
    """'open', 'pre-open', 'closed' (holiday/weekend/out of hours)."""
    now = now or store.now_ist()
    if not signals.is_trading_day(now.date(), signals.holidays()):
        return "closed"
    t = now.time()
    if OPEN <= t < CLOSE:
        return "open"
    if PRE_OPEN <= t < OPEN:
        return "pre-open"
    return "closed"


# ---------------------------------------------------------------- quotes
_cache: dict[str, tuple[float, Quote]] = {}
_lock = threading.Lock()


def _num(x) -> float | None:
    try:
        v = float(str(x).replace(",", ""))
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def parse_nse_quote(symbol: str, js: dict, url: str | None = None) -> Quote:
    """NSE quote-equity JSON -> Quote. Raises LiveUnavailable if there is no usable last price."""
    pi = js.get("priceInfo") or {}
    last = _num(pi.get("lastPrice"))
    if not last or last <= 0:
        raise LiveUnavailable(f"NSE sent no last price for {symbol}")
    hl = pi.get("intraDayHighLow") or {}
    as_of = None
    ts = (js.get("metadata") or {}).get("lastUpdateTime")
    if ts:
        try:
            as_of = datetime.strptime(ts, "%d-%b-%Y %H:%M:%S").isoformat()
        except ValueError:
            as_of = None
    return Quote(symbol=symbol, last=last, open=_num(pi.get("open")), high=_num(hl.get("max")),
                 low=_num(hl.get("min")), prev_close=_num(pi.get("previousClose")), change_pct=_num(pi.get("pChange")),
                 as_of=as_of, source="nse", url=url)


FAIL_PAUSE_S = 300   # after NSE refuses a quote, don't ask again for this long (keeps the screen fast)
_fail: dict = {"until": 0.0, "why": ""}


def quote(symbol: str, ttl: float | None = None) -> Quote:
    """Live quote, cached for LIVE_QUOTE_TTL_S seconds per symbol. One attempt, no retries: a refused
    quote pauses live quotes for FAIL_PAUSE_S so the page never waits on NSE."""
    if LIVE_PROVIDER in ("", "off", "none"):
        raise LiveUnavailable("live quotes are switched off (TT_LIVE_PROVIDER=off)")
    with _lock:
        hit = _cache.get(symbol)
        if hit and _time.time() - hit[0] < (ttl or LIVE_QUOTE_TTL_S):
            return hit[1]
        if _time.time() < _fail["until"]:
            raise LiveUnavailable(_fail["why"])
    url = f"{nse.SITE}/api/quote-equity?symbol={requests.utils.quote(symbol)}"
    try:
        js = nse.client.get(url, retries=1, api=True).json()
    except Exception as e:   # 401/403 from NSE, timeouts, bad JSON
        code = str(e).split(" for ")[0][:40]
        why = f"NSE did not give a live quote ({code or e.__class__.__name__}); trying again in {FAIL_PAUSE_S // 60} min"
        with _lock:
            _fail.update(until=_time.time() + FAIL_PAUSE_S, why=why)
        raise LiveUnavailable(why) from e
    q = parse_nse_quote(symbol, js, url)
    with _lock:
        _cache[symbol] = (_time.time(), q)
    return q


def stale(q: Quote, now: datetime | None = None) -> bool:
    if q.source != "nse" or not q.as_of:
        return False
    now = (now or store.now_ist()).replace(tzinfo=None)
    try:
        return (now - datetime.fromisoformat(q.as_of)).total_seconds() > LIVE_STALE_S
    except ValueError:
        return False


# ---------------------------------------------------------------- plans
def find_plan(symbol: str) -> tuple[dict | None, dict | None]:
    """(plan, call) for a symbol: shares you hold, then another active call, else today's pick."""
    call = store.q1("SELECT * FROM calls WHERE symbol=? AND status IN ('planned','open') "
                    "ORDER BY (status='open' AND mode='live') DESC, id DESC LIMIT 1",
                    (symbol,))
    if call:
        plan = json.loads(call["plan"])
        return (None, None) if plan.get("no_data") else (plan, call)
    sc = signals.latest_scan() or {}
    pick = sc.get("pick") if sc.get("status") == "pick" else None
    if pick and pick.get("symbol") == symbol:
        return pick, None
    return None, None


def _rs(v) -> str:
    return "-" if v is None else f"₹{v:,.2f}"


def _qty(plan: dict, price: float, stop: float) -> int:
    pos = plan.get("position") or {}
    cap = pos.get("capital") or 0
    risk_rs = cap * RISK_PER_TRADE * (pos.get("size_mult") or 1.0)
    if price <= stop or cap <= 0:
        return 0
    q = math.floor(risk_rs / (price - stop))
    return max(0, min(q, math.floor(cap * MAX_POSITION_PCT * (pos.get("size_mult") or 1.0) / price)))


# ---------------------------------------------------------------- the decision
def decide(plan: dict, q: Quote, call: dict | None = None, state: str = "open") -> dict:
    """Apply the plan's rules to a price. Returns {action, title, detail, ...} for the UI and chat."""
    sym = plan["symbol"]
    stop = float(call["stop"]) if call and call.get("stop") is not None else float(plan["stop"])
    lo, limit = (float(x) for x in plan["buy_zone"])
    no_chase = float(plan["no_chase_above"])
    px = q.last
    out = {"symbol": sym, "price": px, "price_source": q.source, "as_of": q.as_of, "day_low": q.low,
           "day_high": q.high, "change_pct": q.change_pct, "stop": stop, "limit": limit, "buy_zone": [lo, limit],
           "no_chase_above": no_chase, "target1": plan.get("target1"), "target2": plan.get("target2"),
           "market": state, "call_id": call["id"] if call else None,
           "status": call["status"] if call else "planned"}
    status = out["status"]

    if status == "open":
        t1_done = bool(call.get("t1_done"))
        t2_done = bool(plan.get("_t2_done"))
        part = max(1, int(round((call.get("qty") or 0) * T1_BOOK_FRACTION)))
        if px <= stop:
            out.update(action="SELL", title=f"Sell {sym}: the stop-loss {_rs(stop)} is reached",
                       detail=f"Price {_rs(px)} is at or below your stop. The rule is to exit, no debate.")
        elif not t1_done and plan.get("target1") and px >= plan["target1"]:
            out.update(action="BOOK", title=f"Book Target 1: sell {min(part, call.get('qty_open') or part)} shares",
                       detail=f"Price {_rs(px)} is at or above Target 1 {_rs(plan['target1'])}. Sell a third, then move "
                              f"your stop to {_rs(holdings.base_price(call, plan))}. Log it with \"I sold\".")
        elif t1_done and not t2_done and plan.get("target2") and px >= plan["target2"]:
            out.update(action="BOOK", title=f"Book Target 2: sell {min(part, call.get('qty_open') or part)} shares",
                       detail=f"Price {_rs(px)} is at or above Target 2 {_rs(plan['target2'])}. Sell another third "
                              "and trail the rest. Log it with \"I sold\".")
        else:
            nxt = plan.get("target2") if t1_done else plan.get("target1")
            out.update(action="HOLD", title=f"Hold {sym}",
                       detail=f"Price {_rs(px)}: {px / stop - 1:.1%} above your stop {_rs(stop)}"
                              + (f", {nxt / px - 1:.1%} below the next target {_rs(nxt)}." if nxt else ".")
                              + " Nothing to do now.")
        return out

    low = q.low if q.low is not None else px
    if px <= stop or (state == "open" and low <= stop):
        out.update(action="SKIP", title=f"Don't buy {sym}: it fell to the stop-loss",
                   detail=f"The price {'is' if px <= stop else 'already touched'} {_rs(stop)} or lower today "
                          f"(now {_rs(px)}, day low {_rs(low)}). The setup has failed before you bought. Skip this trade.")
        return out
    qty = _qty(plan, min(px, limit), stop)
    risk = qty * (min(px, limit) - stop)
    out.update(qty=qty, risk=round(risk, 2))
    if state != "open":
        q_open = _qty(plan, no_chase, stop)
        out.update(action="PLAN", qty=qty,
                   title=f"Before 9:15: buy {sym} at the open if it opens at or below {_rs(no_chase)}",
                   detail=f"This is the tested entry: a buy at the open. Expect about {qty} shares near {_rs(limit)} "
                          f"(at least {q_open} if it opens as high as {_rs(no_chase)}); the stop-loss is {_rs(stop)}. "
                          f"If it opens above {_rs(no_chase)}, don't chase: place a limit buy at {_rs(limit)} instead. "
                          + WAIT_NOTE)
        return out
    if px <= limit:
        out.update(action="BUY", title=f"Buy {qty} {sym} now, at {_rs(px)} or lower",
                   detail=f"{_rs(px)} is {_rs(limit - px)} under the most you should pay ({_rs(limit)}), and above the "
                          f"stop {_rs(stop)}. Use a limit order at {_rs(px)}. {qty} shares risk {_rs(risk)} if the stop "
                          f"is hit. Place the stop-loss {_rs(stop)} straight after the buy. " + WAIT_NOTE)
    elif px <= no_chase:
        out.update(action="WAIT", title=f"Wait: keep a limit buy at {_rs(limit)}",
                   detail=f"{_rs(px)} is above the most you should pay ({_rs(limit)}). Keep a limit order for {qty} "
                          f"shares at {_rs(limit)}; don't raise it. If it doesn't fill, the plan stays valid for "
                          "3 sessions from the signal.")
    else:
        out.update(action="WAIT", title=f"Too high: don't chase above {_rs(no_chase)}",
                   detail=f"{_rs(px)} is above the no-chase price {_rs(no_chase)}. Keep the limit buy at {_rs(limit)} "
                          f"for {qty} shares; it only fills if the price comes back down.")
    return out


def check(symbol: str, price: float | None = None, ttl: float | None = None) -> dict:
    """Decision for one symbol, with a typed price or the live quote."""
    symbol = symbol.upper().strip()
    plan, call = find_plan(symbol)
    if not plan:
        return {"symbol": symbol, "action": "NONE", "title": f"No active plan for {symbol}",
                "detail": "The live check works for today's pick and your open or planned trades. "
                          f"For any other stock, ask \"analyse {symbol}\"."}
    state = market_state()
    warn = None
    last_close = (call or {}).get("last_price") or plan.get("signal_close")
    if price is not None:
        q = Quote(symbol=symbol, last=float(price), source="typed")
    elif state == "closed" and last_close:
        # market shut: the plan for the next open only needs the last close, so don't wait on NSE
        q = Quote(symbol=symbol, last=float(last_close), source="close")
    else:
        try:
            q = quote(symbol, ttl)
        except LiveUnavailable as e:
            last = (call or {}).get("last_price") or plan.get("signal_close")
            if state == "open" or not last:
                return {"symbol": symbol, "action": "NOPRICE", "market": state, "title": "No live price right now",
                        "detail": f"{e}. Type the price you see in your broker app, for example \"{symbol} "
                                  f"{plan['buy_zone'][1]}\", and I'll apply the rules to it.",
                        "limit": plan["buy_zone"][1], "stop": plan["stop"], "no_chase_above": plan["no_chase_above"],
                        "call_id": call["id"] if call else None}
            # market closed: the plan for the next open only needs the last close
            q = Quote(symbol=symbol, last=float(last), source="close")
        if stale(q):
            warn = f"The live price is from {q.as_of[11:16]}; it may be out of date."
    out = decide(plan, q, call, state)
    if state != "open" and price is None and q.source != "close":
        warn = (warn + " " if warn else "") + ("Market is in pre-open: this is the indicative price."
                                               if state == "pre-open" else "Market is closed: this is the last price.")
    out["warning"] = warn
    return out


def check_all() -> dict:
    """Live decisions for the shares you really hold: no paper trades, no pick you have not bought."""
    rows = store.q("SELECT symbol, plan FROM calls WHERE status='open' AND mode='live' ORDER BY id")
    syms = list(dict.fromkeys(r["symbol"] for r in rows if not json.loads(r["plan"]).get("no_data")))
    ttl = LIVE_QUOTE_TTL_S if len(syms) <= 5 else LIVE_MANY_TTL_S    # a long list must not flood NSE
    return {"market": market_state(), "at": store.now_ist().isoformat(timespec="seconds"), "refresh_s": ttl,
            "items": [check(s, ttl=ttl) for s in syms]}


def chat_text(d: dict) -> str:
    lines = [f"{d.get('title')}", d.get("detail") or ""]
    if d.get("price") is not None:
        src = {"typed": "price you typed", "close": "last NSE close"}.get(d.get("price_source"),
                                                                       f"NSE live {(d.get('as_of') or '')[11:16]}")
        if d.get("status") == "open":
            lines.append(f"Price {_rs(d['price'])} ({src}) | stop {_rs(d.get('stop'))} | target 1 "
                         f"{_rs(d.get('target1'))} | target 2 {_rs(d.get('target2'))}")
        else:
            lines.append(f"Price {_rs(d['price'])} ({src}) | buy limit {_rs(d.get('limit'))} | stop {_rs(d.get('stop'))} "
                         f"| no-chase {_rs(d.get('no_chase_above'))}")
    if d.get("warning"):
        lines.append(d["warning"])
    lines.append("Rules-based, not investment advice. You place the order.")
    return "\n".join(x for x in lines if x)

