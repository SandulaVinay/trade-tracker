"""Call tracker: paper fills, stops, targets, trailing, time exits, cause analysis and averaging alerts.

Same rules as the backtest. Paper fills use the next session's NSE OHLC:
  - open within [buy-zone low, no-chase] -> fill at open (a lower open also fills at open)
  - open above no-chase but low <= buy-zone high -> limit fill at buy-zone high
  - otherwise not filled; the plan expires after 3 sessions.
"""
from __future__ import annotations

import bisect
import json
import logging
import threading
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import costs, holdings, news, store, tradeplan
from .config import TIME_EXIT_DAYS, TRAIL_ATR, T1_BOOK_FRACTION, MAX_POSITION_PCT
from .market import compute_indicators, load_panel, regime_series

log = logging.getLogger("tt.tracker")
PLAN_VALID_SESSIONS = 3


def create_call(plan: dict, signal_date: str, mode: str = "paper") -> int | None:
    if store.q1("SELECT id FROM calls WHERE symbol=? AND status IN ('planned','open')", (plan["symbol"],)):
        return None
    with store.tx() as c:
        cur = c.execute("""INSERT INTO calls (created_at, signal_date, symbol, name, strategy, status, mode, plan,
                           stop, last_date, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (store.now_ist().isoformat(), signal_date, plan["symbol"], plan["name"], plan["strategy"],
                         "planned", mode, json.dumps(plan, default=str), plan["stop"], signal_date, ""))
        cid = cur.lastrowid
    event(cid, signal_date, "plan", f"New plan: buy zone Rs {plan['buy_zone'][0]}-{plan['buy_zone'][1]}, "
                                    f"stop Rs {plan['stop']}, T1 Rs {plan['target1']}, T2 Rs {plan['target2']}."
          + (f" Caught up on {store.now_ist():%d %b %Y} from saved NSE data (the app was not running that evening)."
             if plan.get("replayed") else ""))
    return cid


def already_decided(symbol: str, signal_date: str) -> bool:
    """You skipped this very pick, or it has already run its course: a re-scan must not bring it back."""
    return store.q1("""SELECT 1 FROM calls WHERE symbol=? AND signal_date=? AND origin IS NULL
                       AND (status IN ('closed','expired') OR (status='cancelled' AND skip_reason IS NOT NULL))""",
                    (symbol, signal_date)) is not None


def event(cid: int, d: str, kind: str, msg: str, price: float | None = None, qty: int | None = None):
    with store.tx() as c:
        c.execute("INSERT INTO call_events (call_id,date,kind,message,price,qty) VALUES (?,?,?,?,?,?)",
                  (cid, d, kind, msg, price, qty))


def _alerted(cid: int, prefix: str) -> bool:
    """True if this call already has an alert whose message starts with `prefix` (one alert per level)."""
    return store.q1("SELECT 1 FROM call_events WHERE call_id=? AND kind='alert' AND message LIKE ?",
                    (cid, prefix.replace("%", "") + "%")) is not None


def _upd(cid: int, **kw):
    cols = ", ".join(f"{k}=?" for k in kw)
    with store.tx() as c:
        c.execute(f"UPDATE calls SET {cols} WHERE id=?", (*kw.values(), cid))


def _sell(call: dict, d: str, px: float, qty: int, reason: str, kind: str = "exit"):
    val = px * qty
    ch = costs.sell_charges(val)
    realized = (call["realized"] or 0) + val
    charges = (call["charges"] or 0) + ch
    qty_open = call["qty_open"] - qty
    call.update(realized=realized, charges=charges, qty_open=qty_open)
    upd = dict(realized=realized, charges=charges, qty_open=qty_open)
    if qty_open <= 0:
        upd.update(status="closed", exit_date=d, exit_price=round(realized / call["qty"], 2), exit_reason=reason)
        call["status"] = "closed"
    _upd(call["id"], **upd)
    event(call["id"], d, kind, f"{reason}: sold {qty} @ Rs {px:.2f}", px, qty)


def _buy(call: dict, d: str, px: float, qty: int, kind: str = "fill", msg: str = ""):
    val = px * qty
    ch = costs.buy_charges(val)
    new_qty = (call["qty"] or 0) + qty
    avg = ((call["entry_price"] or 0) * (call["qty"] or 0) + val) / new_qty
    call.update(qty=new_qty, qty_open=(call["qty_open"] or 0) + qty, entry_price=avg,
                charges=(call["charges"] or 0) + ch)
    upd = dict(qty=new_qty, qty_open=call["qty_open"], entry_price=round(avg, 2), charges=call["charges"])
    if kind == "fill":
        upd.update(status="open", entry_date=d, highest=px)
        call.update(status="open", entry_date=d, highest=px)
    _upd(call["id"], **upd)
    event(call["id"], d, kind, msg or f"Bought {qty} @ Rs {px:.2f}", px, qty)


def _cause(p, reg, sym: str, i: int, entry_i: int) -> str:
    """Classify a fall since entry: market-wide / sector-wide / stock-specific."""
    s_ret = p.close[sym].iloc[i] / p.close[sym].iloc[entry_i] - 1
    m = reg["index"]
    m_ret = m.iloc[i] / m.iloc[entry_i] - 1
    peers = [x for x in p.close.columns if p.industry.get(x) == p.industry.get(sym) and x != sym]
    sec_ret = float((p.close[peers].iloc[i] / p.close[peers].iloc[entry_i] - 1).median()) if peers else np.nan
    if m_ret <= 0.6 * s_ret:
        return f"market-wide (stock {s_ret:.1%}, Nifty 500 {m_ret:.1%})"
    if np.isfinite(sec_ret) and sec_ret <= 0.6 * s_ret:
        return f"sector-wide (stock {s_ret:.1%}, industry median {sec_ret:.1%}, Nifty 500 {m_ret:.1%})"
    return f"stock-specific (stock {s_ret:.1%}, industry {sec_ret:.1%}, Nifty 500 {m_ret:.1%})"


# ---------------------------------------------------------------- skipped trades: what if you had taken it?
def what_if(plan: dict, p, reg, signal_date: str) -> dict:
    """Follow a skipped plan with the paper-trade rules of update_all (same fill, stop, targets, trailing,
    regime tightening and time exit) without touching the database. Returns how it would have gone."""
    sym = plan["symbol"]
    dates = [str(x.date()) for x in p.dates]
    if sym not in p.close.columns or not dates:
        return {"status": "no_data"}
    signal_i = bisect.bisect_right(dates, signal_date) - 1
    lo, hi = plan["buy_zone"]
    nc, stop = plan["no_chase_above"], plan["stop"]
    qty = max(1, int((plan.get("position") or {}).get("qty") or 0))
    entry = entry_i = None
    qty_open, realized, charges, highest, t1, t2 = qty, 0.0, 0.0, None, False, False
    out: dict = {"qty": qty}

    def sell(d, px, q, reason):
        nonlocal qty_open, realized, charges
        realized += px * q
        charges += costs.sell_charges(px * q)
        qty_open -= q
        if qty_open <= 0:
            out.update(status="closed", exit_date=d, exit_price=round(realized / qty, 2), reason=reason)

    last_i = None
    for i in range(max(signal_i + 1, 1), len(dates)):
        d = dates[i]
        o, h, l, c = (float(x[sym].iloc[i]) for x in (p.open, p.high, p.low, p.close))
        if not np.isfinite(c):
            continue
        last_i = i
        a = float(p.ind["atr"][sym].iloc[i])
        if entry is None:
            fill = o if o <= nc else (hi if l <= hi else None)
            if fill is not None and fill > stop:
                entry, entry_i, highest = fill, i, c
                charges = costs.buy_charges(fill * qty)
                out.update(entry_date=d, entry=round(fill, 2))
            elif i - signal_i >= PLAN_VALID_SESSIONS:
                return {"status": "not_filled", "qty": qty, "until": d,
                        "detail": "The price never came into the buy zone below the no-chase price within 3 sessions."}
            else:
                continue
        if o <= stop:
            sell(d, o, qty_open, "Stop-loss (gap down)")
            break
        if l <= stop:
            sell(d, stop, qty_open, "Stop-loss" if not t1 else "Trailing stop")
            break
        part = max(1, int(round(qty * T1_BOOK_FRACTION)))
        if not t1 and h >= plan["target1"]:
            sell(d, max(o, plan["target1"]), min(part, qty_open), "Target 1 hit")
            t1, stop = True, max(stop, entry)
            if qty_open <= 0:
                break
        if t1 and not t2 and h >= plan["target2"]:
            sell(d, max(o, plan["target2"]), min(part, qty_open), "Target 2 hit")
            t2 = True
            if qty_open <= 0:
                break
        highest = max(highest, c)
        if np.isfinite(a) and t1 and highest - TRAIL_ATR * a > stop:
            stop = round(highest - TRAIL_ATR * a, 2)
        if reg["state"].iloc[i] == "OFF" and np.isfinite(a) and c - 2 * a > stop:
            stop = round(c - 2 * a, 2)
        if i - entry_i >= TIME_EXIT_DAYS and not t1:
            sell(d, c, qty_open, f"Time exit (day {i - entry_i}, Target 1 not reached)")
            break
    if entry is None:
        return {"status": "waiting", "qty": qty, "until": dates[last_i] if last_i is not None else signal_date}
    cost = entry * qty
    if out.get("status") == "closed":
        pnl = realized - cost - charges
    else:
        last_c = float(p.close[sym].iloc[last_i])
        pnl = realized + qty_open * last_c - cost - charges
        out.update(status="open", last_price=round(last_c, 2), stop=stop, qty_open=qty_open)
    out.update(pnl=round(pnl, 2), ret=round(pnl / cost, 4), until=dates[last_i], t1_hit=t1, t2_hit=t2)
    return out


def _unsettled_skips() -> list[dict]:
    """Skipped plans whose what-if is not final yet (still waiting to fill, or still open). Only skips made
    with a reason count: older cancellations (such as a plan superseded by a strategy change) are not yours."""
    rows = store.q("SELECT * FROM calls WHERE status='cancelled' AND skip_reason IS NOT NULL")
    return [r for r in rows if not r["whatif"] or json.loads(r["whatif"]).get("status") in ("waiting", "open", "no_data")]


def update_skipped(p=None, reg=None, rows: list[dict] | None = None) -> int:
    rows = _unsettled_skips() if rows is None else rows
    if not rows:
        return 0
    if p is None:
        start = (date.fromisoformat(min(r["signal_date"] for r in rows)) - timedelta(days=420)).isoformat()
        p = load_panel(start=start)
        compute_indicators(p)
        reg = regime_series(p)
    for r in rows:
        try:
            wi = what_if(json.loads(r["plan"]), p, reg, r["signal_date"])
        except Exception as e:  # a bad row must not stop the evening update
            log.warning("what-if for call %s failed: %s", r["id"], e)
            continue
        _upd(r["id"], whatif=json.dumps(store.clean(wi), default=str))
    return len(rows)


def skipped_summary() -> dict:
    """Your skipped trades and how they would have done if you had taken them."""
    rows = store.q("SELECT id, symbol, name, signal_date, skip_reason, whatif, plan FROM calls "
                   "WHERE status='cancelled' AND skip_reason IS NOT NULL ORDER BY signal_date DESC, id DESC")
    items = []
    for r in rows:
        wi = json.loads(r["whatif"]) if r["whatif"] else {"status": "pending"}
        plan = json.loads(r["plan"])
        items.append({"id": r["id"], "symbol": r["symbol"], "name": r["name"], "signal_date": r["signal_date"],
                      "reason": r["skip_reason"] or "", "strategy": plan.get("strategy_name"),
                      "buy_zone": plan.get("buy_zone"), "stop": plan.get("stop"), "whatif": wi})
    done = [x for x in items if x["whatif"].get("status") == "closed"]
    live = [x for x in items if x["whatif"].get("status") == "open"]
    traded = done + live
    by_reason: dict[str, dict] = {}
    for x in traded:
        k = x["reason"] or "No reason given"
        g = by_reason.setdefault(k, {"reason": k, "count": 0, "pnl": 0.0, "wins": 0, "losses": 0, "open": 0})
        g["count"] += 1
        g["pnl"] = round(g["pnl"] + x["whatif"]["pnl"], 2)
        if x["whatif"]["status"] == "open":
            g["open"] += 1
        else:
            g["wins" if x["whatif"]["pnl"] > 0 else "losses"] += 1
    return {"items": items, "skipped": len(items),
            "would_win": sum(1 for x in done if x["whatif"]["pnl"] > 0),
            "would_lose": sum(1 for x in done if x["whatif"]["pnl"] <= 0),
            "still_open": len(live),
            "not_filled": sum(1 for x in items if x["whatif"].get("status") == "not_filled"),
            "waiting": sum(1 for x in items if x["whatif"].get("status") in ("waiting", "pending", "no_data")),
            "pnl_closed": round(sum(x["whatif"]["pnl"] for x in done), 2),
            "pnl_open": round(sum(x["whatif"]["pnl"] for x in live), 2),
            "by_reason": sorted(by_reason.values(), key=lambda g: -g["count"])}


_walk_lock = threading.Lock()


def update_all(red_flag_check: bool = True, as_of: str | None = None, only: int | None = None) -> dict:
    """Walk every planned/open call through the sessions it has not seen yet, up to `as_of` (default: the
    latest loaded session). Catching up a missed day calls this with that day before replaying its scan.
    `only`: just this call (one you have just added)."""
    with _walk_lock:   # the evening job and a trade being added must not walk the same call twice
        return _update_all(red_flag_check, as_of, only)


def _update_all(red_flag_check: bool, as_of: str | None, only: int | None) -> dict:
    calls = store.q("SELECT * FROM calls WHERE status IN ('planned','open')" + (" AND id=?" if only else ""),
                    (only,) if only else ())
    skipped = [] if only else _unsettled_skips()
    if not calls and not skipped:
        return {"updated": 0}
    start = (date.fromisoformat(min(c["signal_date"] for c in calls + skipped)) - timedelta(days=420)).isoformat()
    p = load_panel(start=start, end=as_of)
    compute_indicators(p)
    reg = regime_series(p)
    dates = [str(x.date()) for x in p.dates]
    update_skipped(p, reg, skipped)
    main, held = (p, reg, dates), None
    # your own holdings and trades can be outside the Nifty 500; they get a panel of their own, so that they do
    # not count in the market breadth
    extra = sorted({c["symbol"] for c in calls if (c["origin"] == "holding" or c["symbol"] not in p.close.columns)})
    if extra:
        try:
            hp = load_panel(symbols=extra, start=start, end=as_of)
            compute_indicators(hp)
            held = (hp, reg.reindex(hp.dates).ffill(), [str(x.date()) for x in hp.dates])
        except RuntimeError:      # none of them has any NSE price
            pass
    n = 0
    for call in calls:
        if call["symbol"] in extra:
            if not held:
                continue
            p, reg, dates = held
        else:
            p, reg, dates = main
        with store.tx():   # a trade's day is saved whole or not at all, so a restart can never repeat half of it
            sym = call["symbol"]
            if sym not in p.close.columns:
                continue
            seen = call["last_date"] or call["signal_date"]
            if seen > dates[-1] or (as_of and seen >= dates[-1]):
                continue  # already walked up to or past this session: never move a call back in time
            plan = json.loads(call["plan"])
            if tradeplan.fix_exit_text(plan):
                _upd(call["id"], plan=json.dumps(plan, default=str))
            mode = call["mode"]
            if call["origin"] and _split_adjust(call, plan, dates[-1]):
                call = {**call, **store.q1("SELECT * FROM calls WHERE id=?", (call["id"],))}
            if plan.get("no_data"):
                continue
            # First session strictly after the last processed date. A date that is not a session in the
            # panel (weekend / holiday manual entry) must not restart the walk from the first bar.
            start_i = bisect.bisect_right(dates, call["last_date"] or call["signal_date"])
            # Position of the signal session (last session on or before the signal date).
            signal_i = bisect.bisect_right(dates, call["signal_date"]) - 1
            last_i = None
            for i in range(max(start_i, 1), len(dates)):
                d = dates[i]
                last_i = i
                o, h, l, c = (float(x[sym].iloc[i]) for x in (p.open, p.high, p.low, p.close))
                if not np.isfinite(c):
                    continue
                a = float(p.ind["atr"][sym].iloc[i])
                if call["status"] == "planned":
                    if mode == "live":
                        break  # live calls are filled by the user, not simulated
                    sessions = i - signal_i
                    lo, hi = plan["buy_zone"]
                    nc = plan["no_chase_above"]
                    fill = None
                    if o <= nc:
                        fill = o
                    elif l <= hi:
                        fill = hi
                    if fill is not None and plan["position"]["qty"] > 0 and fill > plan["stop"]:
                        call.update(qty=0, qty_open=0, entry_price=0)
                        _buy(call, d, fill, int(plan["position"]["qty"]), "fill",
                             f"Paper fill {plan['position']['qty']} @ Rs {fill:.2f} (open Rs {o:.2f})")
                        call["stop"] = plan["stop"]
                        call["highest"] = c
                        call["entry_i"] = i
                    elif sessions >= PLAN_VALID_SESSIONS:
                        _upd(call["id"], status="expired", exit_reason="not filled within 3 sessions")
                        event(call["id"], d, "expired", "Plan expired: price never traded in the buy zone below the no-chase level.")
                        call["status"] = "expired"
                        break
                    else:
                        continue
                # ---- open position management (same rules as backtest)
                stop = call["stop"]
                if mode == "paper":
                    if o <= stop:
                        _sell(call, d, o, call["qty_open"], "Stop-loss (gap down)")
                        break
                    if l <= stop:
                        _sell(call, d, stop, call["qty_open"], "Stop-loss" if not call["t1_done"] else "Trailing stop")
                        break
                    if not call["t1_done"] and h >= plan["target1"]:
                        q = max(1, int(round(call["qty"] * T1_BOOK_FRACTION)))
                        _sell(call, d, max(o, plan["target1"]), min(q, call["qty_open"]), "Target 1 hit", "target")
                        call["t1_done"] = 1
                        stop = max(stop, call["entry_price"])
                        _upd(call["id"], t1_done=1)
                        if call["status"] == "closed":
                            break
                    if call["t1_done"] and not plan.get("_t2_done") and h >= plan["target2"]:
                        q = max(1, int(round(call["qty"] * T1_BOOK_FRACTION)))
                        _sell(call, d, max(o, plan["target2"]), min(q, call["qty_open"]), "Target 2 hit", "target")
                        plan["_t2_done"] = True
                        _upd(call["id"], plan=json.dumps(plan, default=str))
                        if call["status"] == "closed":
                            break
                else:  # live: the user places the orders; alert once per level, book it when they log the sale
                    if l <= stop and not _alerted(call["id"], f"Price touched stop Rs {stop:.2f}"):
                        event(call["id"], d, "alert", f"Price touched stop Rs {stop:.2f} (low Rs {l:.2f}). Rule: exit.")
                    part = max(1, int(round(call["qty"] * T1_BOOK_FRACTION)))
                    if not call["t1_done"] and h >= plan["target1"] and not _alerted(call["id"], "Target 1"):
                        event(call["id"], d, "alert", f"Target 1 Rs {plan['target1']} reached (high Rs {h:.2f}). Rule: sell "
                              f"{min(part, call['qty_open'])} shares, then move your stop to "
                              f"{_base_words(call, plan)} Rs {holdings.base_price(call, plan):.2f}. Log the sale with \"I sold\".")
                    if (call["t1_done"] and not plan.get("_t2_done") and h >= plan["target2"]
                            and not _alerted(call["id"], "Target 2")):
                        event(call["id"], d, "alert", f"Target 2 Rs {plan['target2']} reached (high Rs {h:.2f}). Rule: sell "
                              f"{min(part, call['qty_open'])} more shares and trail the rest. Log the sale with \"I sold\".")
                highest = max(call["highest"] or c, c)
                if np.isfinite(a) and call["t1_done"]:
                    new = highest - TRAIL_ATR * a
                    if new > stop:
                        stop = round(new, 2)
                        event(call["id"], d, "trail", f"Trailing stop raised to Rs {stop:.2f}")
                if reg["state"].iloc[i] == "OFF" and np.isfinite(a) and c - 2 * a > stop:
                    stop = round(c - 2 * a, 2)
                    event(call["id"], d, "regime", f"Market regime OFF: stop tightened to Rs {stop:.2f} (2x ATR)")
                call.update(stop=stop, highest=highest)
                _upd(call["id"], stop=stop, highest=highest, trail_stop=stop)
                # first session on or after the entry date (a weekend manual entry counts from the next session)
                entry_i = min(bisect.bisect_left(dates, call["entry_date"]), i) if call["entry_date"] else i
                days_held = i - entry_i
                if mode == "paper" and days_held >= TIME_EXIT_DAYS and not call["t1_done"]:
                    _sell(call, d, c, call["qty_open"], f"Time exit (day {days_held}, Target 1 not reached)")
                    break
                # cause analysis + averaging conditions when below entry
                if call["origin"] != "holding" and c < call["entry_price"] * 0.95 and days_held >= 1:
                    cause = _cause(p, reg, sym, i, entry_i)
                    lows = p.low[sym].iloc[max(0, i - 15):i + 1]
                    higher_low = len(lows) > 10 and lows.iloc[-5:].min() > lows.iloc[:-5].min()
                    above20 = c > float(p.ind["sma20"][sym].iloc[i])
                    ok = cause.startswith("market") and higher_low and above20 and not call["averaged"]
                    flag = {"date": d, "cause": cause, "higher_low": bool(higher_low), "above_20dma": bool(above20),
                            "average_ok": bool(ok)}
                    prev = json.loads(call["notes"] or "{}") if (call["notes"] or "").startswith("{") else {}
                    if prev.get("cause_kind") != cause.split(" ")[0] or prev.get("average_ok") != ok:
                        event(call["id"], d, "cause", f"Down {c / call['entry_price'] - 1:.1%} from entry. Cause: {cause}. "
                              + ("Averaging conditions MET (one tranche allowed)." if ok else
                                 "Stock-specific: exit, do not average." if cause.startswith("stock") else
                                 "Averaging conditions not met: wait."))
                    flag["cause_kind"] = cause.split(" ")[0]
                    _upd(call["id"], notes=json.dumps(flag))
                    call["notes"] = json.dumps(flag)
            if call["status"] in ("open", "planned"):
                _upd(call["id"], last_date=dates[-1], last_price=float(p.raw_close[sym].dropna().iloc[-1]))
                if call["origin"] == "holding":
                    chk = holdings.assess(p, sym, call, plan, str(reg["state"].iloc[-1]))
                    _upd(call["id"], notes=json.dumps({"date": dates[-1], "average_ok": chk["average_ok"], "check": chk}))
            elif call["status"] in ("closed", "expired") and last_i is not None:
                # the call ended during this walk: record the session it ended on, not the previous bar
                _upd(call["id"], last_date=dates[last_i], last_price=float(p.raw_close[sym].iloc[last_i]))
            n += 1
    p, reg, dates = main
    # red-flag check for open positions (Tier-1 filings)
    if red_flag_check:
        today = date.fromisoformat(dates[-1])
        for call in store.q("SELECT * FROM calls WHERE status='open'"):
            for f in news.announcements(call["symbol"], today, days=3):
                if f.extra["red_flags"] and not store.q1(
                        "SELECT 1 FROM call_events WHERE call_id=? AND kind='redflag' AND message LIKE ?",
                        (call["id"], f"%{f.key}%")):
                    event(call["id"], f.as_of, "redflag",
                          f"RED FLAG ({', '.join(f.extra['red_flags'])}) in NSE filing {f.as_of} [{f.key}]: {f.url}. Rule: exit.")
    return {"updated": n, "data_date": dates[-1]}


def _base_words(call: dict, plan: dict) -> str:
    return "your buy price" if holdings.base_price(call, plan) == call["entry_price"] else "the price it had when you added it,"


def _split_adjust(call: dict, plan: dict, upto: str) -> bool:
    """A split or bonus after you added your own trade: more shares at a lower price. Without this, the lower
    price would look like a crash through the stop."""
    done = plan.get("adjusted") or []
    acts = [a for a in store.q("SELECT ex_date, EXP(SUM(LN(factor))) f FROM corp_actions WHERE symbol=? AND ex_date>? AND ex_date<=? "
                               "GROUP BY ex_date", (call["symbol"], max(call["signal_date"], call["entry_date"] or ""), upto))
            if a["ex_date"] not in done and a["f"] and a["f"] > 0]
    for a in acts:
        f = a["f"]
        px = store.q("SELECT close FROM prices WHERE symbol=? AND date>=? ORDER BY date LIMIT 1", (call["symbol"], a["ex_date"])) + \
            store.q("SELECT close FROM prices WHERE symbol=? AND date<? ORDER BY date DESC LIMIT 1", (call["symbol"], a["ex_date"]))
        if len(px) < 2 or not 0.6 * f <= px[0]["close"] / px[1]["close"] <= 1.6 * f:   # the price must confirm it
            continue
        for k in ("stop", "trail_stop", "highest", "entry_price"):
            call[k] = round(call[k] * f, 4) if call[k] else call[k]
        for k in ("stop", "target1", "target2", "signal_close", "no_chase_above"):
            plan[k] = round(plan[k] * f, 2) if plan.get(k) else plan.get(k)
        if plan.get("buy_zone"):
            plan["buy_zone"] = [round(x * f, 2) for x in plan["buy_zone"]]
        call["qty"], call["qty_open"] = int(round((call["qty"] or 0) / f)), int(round((call["qty_open"] or 0) / f))
        plan["adjusted"] = done = done + [a["ex_date"]]
        _upd(call["id"], plan=json.dumps(plan, default=str), **{k: call[k] for k in ("stop", "trail_stop", "highest", "entry_price", "qty", "qty_open")})
        event(call["id"], a["ex_date"], "info", f"Split or bonus: now {call['qty_open']} shares, and every price level is "
              f"multiplied by {f:.4g}. Your total cost is the same.")
    return bool(acts)


# ---------------------------------------------------------------- trades you add yourself
def _own_plan(sym: str, price: float, qty: int, d: str, p=None) -> dict:
    """Stop and targets for a trade the user made: the active strategy's rules on the last close before the
    purchase, which is what a pick bought that day would have had. `p`: a panel already loaded up to that close."""
    from . import signals
    from .config import DEFAULT_CAPITAL
    from .strategies import BY_KEY, signals as strat_signals
    key, m = signals.active_strategy()
    before = date.fromisoformat(d) - timedelta(days=1)
    short = f"Not enough NSE price history for {sym} before {d} to work out a stop-loss and targets."
    if p is None:
        try:
            p = load_panel(symbols=[sym], start=(before - timedelta(days=560)).isoformat(), end=before.isoformat())
        except RuntimeError:
            raise ValueError(short) from None
        compute_indicators(p)
    row = signals._row(p, sym)
    day = str(p.dates[-1].date())
    if not row["atr"] or not np.isfinite(row["close"]) or (before - date.fromisoformat(day)).days > 15:
        raise ValueError(short)
    capital = store.kv_get("capital") or DEFAULT_CAPITAL
    name = BY_KEY[key].name

    def build(r):
        return tradeplan.build(sym, str(p.names[sym]), r, (m or {}).get("full", {}), capital, 1.0, key, name)
    plan = build(row)
    basis = f"the NSE close of {day}"
    if not plan["stop"] < price <= plan["no_chase_above"]:   # bought far from that close: measure from your price
        plan, basis = build({**row, "close": price}), "your buy price"
    plan["stop_reason"] = (f"You added this trade. Its stop and targets follow the {name} rules, worked out from {basis}: "
                           f"stop {tradeplan.STOP_ATR}x ATR(14) below it (ATR = Rs {row['atr']:.2f}).")
    fired = not BY_KEY[key].monthly and "sector" not in BY_KEY[key].filters and bool(strat_signals(BY_KEY[key], p)[0][sym].iloc[-1])
    if fired:
        plan["signal_fired"] = day
        plan["stop_reason"] += f" The app's own buy signal fired on it on {day}."
    plan["position"].update(qty=qty, value=round(qty * price, 2), pct_capital=round(100 * qty * price / capital, 2),
                            max_loss=round(qty * (price - plan["stop"]), 2),
                            max_loss_pct=round(100 * qty * (price - plan["stop"]) / capital, 2))
    plan["averaging"]["max_add_qty"] = qty
    plan.update(industry=str(p.industry[sym]), data_date=day, own=True,
                chart=[{"date": str(x.date()), "close": round(float(v), 2)}
                       for x, v in p.raw_close[sym].iloc[-180:].dropna().items()])
    return plan


def add_own(symbol: str, price: float, qty: int, d: str | None = None) -> dict:
    """Record shares the user bought at the broker, whether or not the app picked the stock. Followed as a
    real-money trade: the app raises alerts, the user logs the sales."""
    today = store.now_ist().date().isoformat()
    d = _range_date(d, "buy") or today
    if d > today:
        raise ValueError("the buy date cannot be in the future")
    if not price or not price > 0:
        raise ValueError("a positive price is required")
    if not qty or qty <= 0:
        raise ValueError("quantity must be positive")
    rows = store.q("SELECT id, status, mode, signal_date FROM calls WHERE symbol=? AND status IN ('planned','open')", (symbol,))
    if any(r["status"] == "open" and r["mode"] == "live" for r in rows):
        raise ValueError(f"{symbol} is already in your trades as a real-money trade")
    picked = next((r for r in rows if r["status"] == "planned" and r["signal_date"] < d), None)
    if picked:   # it is the app's own pick, still waiting: this is "I bought it"
        with store.tx():
            manual(picked["id"], "live", 0.0)
            return manual(picked["id"], "buy", price, qty, d)
    plan = _own_plan(symbol, price, qty, d)
    last = store.q1("SELECT close FROM prices WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 1", (symbol, d))
    with store.tx() as c:
        cid = c.execute("""INSERT INTO calls (created_at, signal_date, symbol, name, strategy, status, mode, plan, stop,
                           last_date, last_price, notes, origin) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (store.now_ist().isoformat(), plan["data_date"], symbol, plan["name"], plan["strategy"], "planned",
                         "live", json.dumps(plan, default=str), plan["stop"], d, last["close"] if last else None, "",
                         "own")).lastrowid
        call = store.q1("SELECT * FROM calls WHERE id=?", (cid,))
        _buy(call, d, price, qty, "fill", f"You added this trade: bought {qty} @ Rs {price:.2f}")
        event(cid, d, "plan", f"Levels: stop Rs {plan['stop']}, T1 Rs {plan['target1']}, T2 Rs {plan['target2']}.")
    return store.q1("SELECT * FROM calls WHERE id=?", (cid,))


def remove_own(call_id: int) -> None:
    """Undo a trade added by mistake. The app's own picks stay: they are its record."""
    call = store.q1("SELECT origin FROM calls WHERE id=?", (call_id,))
    if not call:
        raise CallNotFound("call not found")
    if call["origin"] not in ("own", "holding"):
        raise ValueError("only a trade you added yourself can be removed")
    with store.tx() as c:
        c.execute("DELETE FROM call_events WHERE call_id=?", (call_id,))
        c.execute("DELETE FROM calls WHERE id=?", (call_id,))


# ---------------------------------------------------------------- manual actions
class CallNotFound(ValueError):
    """Unknown call id (a ValueError so existing callers such as chat keep working)."""


def averaging_allowed(call: dict) -> tuple[bool, str]:
    """One add is allowed only when the latest session's check (written by update_all) says the fall is
    market-wide, with a higher low and a close back above the 20-DMA."""
    if call["status"] != "open" or call["averaged"]:
        return False, "averaging not allowed (not open or already averaged once)"
    flag = json.loads(call["notes"]) if (call["notes"] or "").startswith("{") else {}
    current = flag.get("date") == call["last_date"]
    if current and flag.get("average_ok"):
        return True, ""
    if call.get("origin") == "holding":
        return False, (flag.get("check") or {}).get("add") or "no evening check yet: the app decides after the next update"
    return False, ("averaging conditions are not met on the latest check: the fall must be market-wide, "
                   "with a higher low and a close back above the 20-DMA"
                   + (f" (latest check: {flag['cause']})" if current and flag.get("cause") else ""))


def manual(call_id: int, action: str, price: float, qty: int | None = None, d: str | None = None,
           reason: str | None = None) -> dict:
    call = store.q1("SELECT * FROM calls WHERE id=?", (call_id,))
    if not call:
        raise CallNotFound("call not found")
    d = d or store.now_ist().date().isoformat()
    if action in ("buy", "average", "sell"):
        if price is None or not price > 0:
            raise ValueError("a positive price is required")
        if qty is not None and qty <= 0:
            raise ValueError("quantity must be positive")
    if action == "buy":
        if call["status"] != "planned":
            raise ValueError("call is not in planned state")
        qty = qty or json.loads(call["plan"])["position"]["qty"]
        call.update(qty=0, qty_open=0, entry_price=0)
        _buy(call, d, price, qty, "fill", f"Bought {qty} @ Rs {price:.2f} (manual)")
        _upd(call_id, last_date=d)
    elif action == "average":
        if call["status"] != "open" or call["averaged"]:
            raise ValueError("averaging not allowed (not open or already averaged once)")
        ok, why = averaging_allowed(call)
        if not ok:
            raise ValueError(why)
        plan = json.loads(call["plan"])
        qty = min(qty or call["qty"], call["qty"])
        cap = plan["position"]["capital"]
        if (call["qty_open"] + qty) * price > MAX_POSITION_PCT * cap:
            qty = max(0, int(MAX_POSITION_PCT * cap / price) - call["qty_open"])
        if qty <= 0:
            raise ValueError("position already at the maximum size")
        _buy(call, d, price, qty, "average", f"Averaged {qty} @ Rs {price:.2f} (one tranche)")
        _upd(call_id, averaged=1)
    elif action == "sell":
        if call["status"] != "open":
            raise ValueError("call is not open")
        qty = min(qty or call["qty_open"], call["qty_open"])
        _sell(call, d, price, qty, "Manual exit")
        if call["status"] == "open":   # a partial sale at a target books that target (1% leeway for the fill)
            plan = json.loads(call["plan"])
            if plan.get("no_data"):
                pass
            elif not call["t1_done"] and price >= 0.99 * plan["target1"]:
                new_stop = round(max(call["stop"] or 0, holdings.base_price(call, plan)), 2)
                _upd(call_id, t1_done=1, stop=new_stop, trail_stop=new_stop)
                event(call_id, d, "target", f"Target 1 booked: sold {qty} @ Rs {price:.2f}")
            elif call["t1_done"] and not plan.get("_t2_done") and price >= 0.99 * plan["target2"]:
                plan["_t2_done"] = True
                _upd(call_id, plan=json.dumps(plan, default=str))
                event(call_id, d, "target", f"Target 2 booked: sold {qty} @ Rs {price:.2f}")
    elif action == "cancel":
        if call["status"] != "planned":
            raise ValueError("only a planned (unfilled) call can be cancelled; sell an open position instead")
        reason = (reason or "").strip()[:300]
        if not reason:
            raise ValueError("say why you are skipping it; the app tracks how your skipped trades would have done")
        _upd(call_id, status="cancelled", exit_reason="skipped by you", skip_reason=reason)
        event(call_id, d, "cancel", f"Skipped by you. Reason: {reason}. The app keeps following the plan to show "
                                    "how it would have done.")
    elif action == "live":
        if call["status"] not in ("planned", "open"):
            raise ValueError("call is not active")
        _upd(call_id, mode="live")
        event(call_id, d, "mode", "Marked as a live trade (no simulated fills)")
    else:
        raise ValueError(f"unknown action '{action}'")
    return store.q1("SELECT * FROM calls WHERE id=?", (call_id,))


_NOT_HOLDING = "COALESCE(origin,'')<>'holding'"    # what you bought without the app is not its record


def summary() -> dict:
    closed = store.q(f"SELECT * FROM calls WHERE status='closed' AND {_NOT_HOLDING}")
    out = {"closed": len(closed)}
    if closed:
        pnl = [(c["realized"] - c["entry_price"] * c["qty"] - c["charges"]) for c in closed]
        rets = [x / (c["entry_price"] * c["qty"]) for x, c in zip(pnl, closed)]
        wins = [r for r in rets if r > 0]
        losses = [r for r in rets if r <= 0]
        out.update(win_rate=len(wins) / len(closed), avg_win=float(np.mean(wins)) if wins else 0,
                   avg_loss=float(np.mean(losses)) if losses else 0, total_pnl=float(sum(pnl)),
                   expectancy=float(np.mean(rets)))
    out["open"] = store.q1(f"SELECT COUNT(*) n FROM calls WHERE status='open' AND {_NOT_HOLDING}")["n"]
    out["planned"] = store.q1("SELECT COUNT(*) n FROM calls WHERE status='planned'")["n"]
    return out


def _range_date(value: str | None, label: str) -> str | None:
    if value is None or value == "":
        return None
    try:
        d = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"invalid {label} date '{value}'; use YYYY-MM-DD") from None
    if d.isoformat() != value:
        raise ValueError(f"invalid {label} date '{value}'; use YYYY-MM-DD")
    return value


def _booked(c: dict) -> float:
    """Profit on the shares already sold from a trade that is still open."""
    return (c["realized"] or 0) - (c["entry_price"] or 0) * ((c["qty"] or 0) - (c["qty_open"] or 0))


def _open_pnl(c: dict) -> float:
    return _booked(c) + (c["last_price"] - c["entry_price"]) * (c["qty_open"] or 0) - (c["charges"] or 0)


def _call_pnl(c: dict) -> float:
    return ((c["realized"] or 0) - (c["entry_price"] or 0) * (c["qty"] or 0)
            - (c["charges"] or 0))


def _stop_hit(c: dict) -> bool:
    reason = (c["exit_reason"] or "").lower()
    return "stop-loss" in reason or "trailing stop" in reason


def dashboard(date_from: str | None = None, date_to: str | None = None) -> dict:
    dfrom, dto = _range_date(date_from, "'from'"), _range_date(date_to, "'to'")
    if dfrom and dto and dfrom > dto:
        raise ValueError("'from' date must not be after 'to' date")
    where, args = [], []
    if dfrom:
        where.append("signal_date >= ?")
        args.append(dfrom)
    if dto:
        where.append("signal_date <= ?")
        args.append(dto)
    sql = "SELECT * FROM calls" + (" WHERE " + " AND ".join(where) if where else "")
    listed = store.q(sql + " ORDER BY signal_date DESC, id DESC", tuple(args))
    rows = [c for c in listed if c["origin"] != "holding"]
    listed = [c for c in listed if c["origin"] != "holding" or c["status"] == "closed"]
    target_ids = {r["call_id"] for r in store.q("SELECT DISTINCT call_id FROM call_events WHERE kind='target'")}

    triggered = [c for c in rows if c["entry_date"] is not None]
    not_triggered = [c for c in rows if c["status"] in ("expired", "cancelled")]
    pending = [c for c in rows if c["status"] == "planned"]
    open_calls = [c for c in rows if c["status"] == "open"]
    closed = [c for c in rows if c["status"] == "closed"]
    wins = [c for c in closed if _call_pnl(c) > 0]
    stop_hits = [c for c in closed if _stop_hit(c)]

    calls = []
    for c in listed:
        r = {"pnl": None, "ret": None}
        r.update({k: c[k] for k in ("id", "symbol", "origin", "status", "signal_date", "entry_date", "entry_price",
                                    "qty", "exit_reason", "last_price")})
        if c["status"] == "closed":
            pnl = _call_pnl(c)
            cost = (c["entry_price"] or 0) * (c["qty"] or 0)
            r["pnl"] = round(pnl, 2)
            r["ret"] = pnl / cost if cost else None
        elif c["status"] == "open" and c["entry_price"] and c["last_price"]:
            r["pnl"] = round(_open_pnl(c), 2)
            r["ret"] = r["pnl"] / (c["entry_price"] * c["qty"]) if c["qty"] else None
        if c["status"] == "cancelled" and c.get("skip_reason"):
            r["skip_reason"] = c["skip_reason"]
            r["whatif"] = json.loads(c["whatif"]) if c.get("whatif") else None
        calls.append(r)

    invested = sum((c["entry_price"] or 0) * (c["qty"] or 0) for c in triggered)
    # shares already sold at a target count as booked, though the trade is still open
    realized = sum(_call_pnl(c) for c in closed) + sum(_booked(c) for c in open_calls)
    priced_open = [c for c in open_calls if all(c[k] is not None for k in ("last_price", "qty_open", "entry_price"))]
    open_value = sum(c["last_price"] * c["qty_open"] for c in priced_open)
    unrealized = open_value - sum(c["entry_price"] * c["qty_open"] for c in priced_open) - sum(c["charges"] or 0 for c in priced_open)
    return {
        "range": {"from": dfrom, "to": dto}, "total_calls": len(rows), "triggered": len(triggered),
        "not_triggered": len(not_triggered), "pending": len(pending), "open": len(open_calls),
        "closed": len(closed), "wins": len(wins), "losses": len(closed) - len(wins),
        "accuracy": len(wins) / len(closed) if closed else None,
        "target_hits": sum(1 for c in rows if c["id"] in target_ids), "stop_hits": len(stop_hits),
        "other_closes": sum(1 for c in closed if c["id"] not in target_ids and not _stop_hit(c)),
        "invested": invested, "open_value": open_value, "realized_pnl": realized,
        "unrealized_pnl": unrealized, "net_pnl": realized + unrealized, "calls": calls,
    }


def to_average() -> list[dict]:
    rows = []
    for c in store.q("SELECT * FROM calls WHERE status='open'"):
        try:
            n = json.loads(c["notes"] or "{}")
        except json.JSONDecodeError:
            n = {}
        if n.get("cause"):
            rows.append({"id": c["id"], "symbol": c["symbol"], "name": c["name"], "entry": c["entry_price"],
                         "last": c["last_price"], "stop": c["stop"], "cause": n["cause"],
                         "average_ok": n.get("average_ok"), "higher_low": n.get("higher_low"),
                         "above_20dma": n.get("above_20dma"), "date": n.get("date"), "averaged": c["averaged"]})
    return rows


# ---------------------------------------------------------------- home screen
def _sessions_held(symbol: str, entry_date: str | None, last_date: str | None) -> int | None:
    if not entry_date or not last_date or last_date < entry_date:
        return None
    r = store.q1("SELECT COUNT(DISTINCT date) n FROM prices WHERE symbol=? AND date>=? AND date<=?",
                 (symbol, entry_date, last_date))
    return int(r["n"]) if r else None


def next_steps(call: dict, plan: dict, events: list[dict], held: int | None) -> list[dict]:
    """Plain-language to-do items for one call. level: 'act' (do something), 'wait' or 'info'."""
    from .config import REVIEW_DAYS
    rs = lambda v: f"₹{v:,.2f}" if v is not None else "-"  # noqa: E731
    status, live = call["status"], call["mode"] == "live"
    last = call.get("last_date")
    # the latest session's events, plus anything logged by hand after it (e.g. a sale earlier today)
    today_ev = [e for e in events if last and e["date"] >= last]
    out: list[dict] = []
    if status == "planned":
        zone = plan.get("buy_zone") or [None, None]
        qty = (plan.get("position") or {}).get("qty")
        if live:
            out.append({"level": "act", "title": f"Buy {qty} shares at {rs(zone[1])} or lower",
                        "detail": f"Use a limit order. Skip it if the price opens above {rs(plan.get('no_chase_above'))}. "
                                  "Log the price with “I bought it” once filled."})
        else:
            out.append({"level": "wait", "title": "Waiting to buy",
                        "detail": f"Paper trade: it fills automatically if a session opens at or below "
                                  f"{rs(plan.get('no_chase_above'))}, or dips to {rs(zone[1])}. The plan expires after "
                                  f"{PLAN_VALID_SESSIONS} sessions without a fill."})
        return out
    if status != "open":
        return out
    holding = call.get("origin") == "holding"
    if plan.get("no_data"):
        return [{"level": "wait", "title": "Recorded only", "detail": plan["no_data_reason"]}]
    # Live alerts are raised once per level, so they stay on the to-do list until the sale is logged.
    alerts = [e["message"] for e in events if e["kind"] == "alert"]
    def pending(prefix):  # noqa: E306
        return next((m for m in reversed(alerts) if m.startswith(prefix)), None)
    if call["stop"] is not None and (m := pending(f"Price touched stop Rs {call['stop']:.2f}")):
        out.append({"level": "act", "title": "Stop-loss touched: sell", "detail": m})
    if not call["t1_done"] and (m := pending("Target 1")):
        out.append({"level": "act", "title": "Target reached: book profit", "detail": m})
    elif call["t1_done"] and not plan.get("_t2_done") and (m := pending("Target 2")):
        out.append({"level": "act", "title": "Target reached: book profit", "detail": m})
    for e in today_ev:
        k, msg = e["kind"], e["message"]
        if k == "redflag" or (k == "cause" and "do not average" in msg):
            out.append({"level": "act", "title": "Exit this position", "detail": msg})
        elif k == "target" and live and msg.startswith("Target 1"):
            out.append({"level": "act", "title": f"Raise your stop-loss to {rs(call['stop'])}",
                        "detail": msg + f". Move the stop to {rs(call['stop'])}: modify your stop-loss order (or GTT) "
                                        "at the broker. The trailing stop starts now."})
        elif k in ("trail", "regime"):
            out.append({"level": "act", "title": f"Raise your stop-loss to {rs(call['stop'])}",
                        "detail": msg + ". Modify your stop-loss order (or GTT) at the broker."})
        elif k == "target":
            out.append({"level": "info", "title": "Target hit: profit booked", "detail": msg + (
                ". Stop moved to the buy price, so this trade can no longer lose money." if "Target 1" in msg else ".")})
        elif k == "cause" and "MET" in msg:
            out.append({"level": "info", "title": "Averaging allowed (one time)", "detail": msg})
    if holding:
        chk = (json.loads(call["notes"]) if (call["notes"] or "").startswith("{") else {}).get("check") or {}
        if not any(s["level"] == "act" for s in out):
            out.append({"level": "act" if chk.get("verdict") == "ADD" else "wait", "title": chk.get("title", "Hold"),
                        "detail": chk.get("detail", "Its first check runs with the next update.")})
        return out
    if held is not None and not call["t1_done"]:
        if held >= TIME_EXIT_DAYS - 5:
            out.append({"level": "act" if held >= TIME_EXIT_DAYS else "info",
                        "title": f"Day {held} of {TIME_EXIT_DAYS}: time exit is near",
                        "detail": f"If Target 1 is not reached by day {TIME_EXIT_DAYS}, sell at the close."})
        elif held == REVIEW_DAYS:
            out.append({"level": "info", "title": f"Day {REVIEW_DAYS} review",
                        "detail": "Halfway check: the plan stays the same unless a rule above says otherwise."})
    if not any(s["level"] == "act" for s in out):
        out.append({"level": "wait", "title": "Hold",
                    "detail": f"Keep your stop-loss at {rs(call['stop'])}. Nothing to do today."})
    return out


def positions(recent_days: int = 7) -> list[dict]:
    """Open and planned calls (plus calls closed in the last few days) with levels, P&L and next steps."""
    rows = store.q("SELECT * FROM calls WHERE status IN ('open','planned') OR "
                   "(status IN ('closed','expired') AND last_date >= date((SELECT MAX(date) FROM prices), ?)) "
                   "ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'planned' THEN 1 ELSE 2 END, id DESC",
                   (f"-{recent_days} days",))
    out = []
    for c in rows:
        plan = json.loads(c["plan"] or "{}")
        events = store.q("SELECT date, kind, message, price, qty FROM call_events WHERE call_id=? ORDER BY id", (c["id"],))
        held = _sessions_held(c["symbol"], c["entry_date"], c["last_date"]) if c["status"] == "open" else None
        pnl = ret = None
        if c["entry_price"] and c["qty"]:
            cost = c["entry_price"] * c["qty"]
            if c["status"] == "closed":
                pnl = (c["realized"] or 0) - cost - (c["charges"] or 0)
            elif c["last_price"]:
                pnl = (c["realized"] or 0) + c["last_price"] * (c["qty_open"] or 0) - cost - (c["charges"] or 0)
            ret = pnl / cost if pnl is not None else None
        pos = plan.get("position") or {}
        out.append({
            "id": c["id"], "symbol": c["symbol"], "name": c["name"], "status": c["status"], "mode": c["mode"],
            "origin": c["origin"], "signal_fired": plan.get("signal_fired"), "no_data": bool(plan.get("no_data")),
            "check": (json.loads(c["notes"]) if (c["notes"] or "").startswith("{") else {}).get("check"),
            "strategy": c["strategy"], "industry": plan.get("industry"), "signal_date": c["signal_date"],
            "entry_date": c["entry_date"], "entry_price": c["entry_price"], "qty": c["qty"] or pos.get("qty"),
            "qty_open": c["qty_open"], "stop": c["stop"], "last_price": c["last_price"], "last_date": c["last_date"],
            "exit_date": c["exit_date"], "exit_price": c["exit_price"], "exit_reason": c["exit_reason"],
            "t1_done": bool(c["t1_done"]), "averaged": bool(c["averaged"]), "pnl": pnl, "ret": ret,
            "sessions_held": held, "time_exit_day": TIME_EXIT_DAYS,
            "buy_zone": plan.get("buy_zone"), "no_chase_above": plan.get("no_chase_above"),
            "plan_stop": plan.get("stop"), "target1": plan.get("target1"), "target2": plan.get("target2"),
            "t2_done": bool(plan.get("_t2_done")), "max_loss": pos.get("max_loss"), "value": pos.get("value"),
            "steps": next_steps(c, plan, events, held),
        })
    return out
