"""Plain-language explanation of a daily pick: why this stock, which buy conditions it met (with the actual
values), and how the strategy works. Built from the same numbers the scan used, so it never claims a rule
the code did not check."""
from __future__ import annotations

import json
from datetime import date

from .config import (BREADTH_ON, CHASE_ATR, MAX_ABOVE_50DMA, MAX_NEW_ENTRIES_PER_MONTH, MAX_OPEN_POSITIONS,
                     MAX_SECTOR_POSITIONS, MIN_MEDIAN_TURNOVER_CR, MIN_PRICE, NEAR_52W_HIGH, REGIME_PARTIAL_SIZE,
                     RESULTS_BLACKOUT_DAYS, RISK_PER_TRADE, STOP_ATR, TARGET1_R, TARGET2_R, TIME_EXIT_DAYS,
                     TRAIL_ATR)


def _rs(v) -> str:
    return "-" if v is None else f"Rs {v:,.2f}"


def _pct(v, signed: bool = True) -> str:
    return "-" if v is None else (f"{v:+.1%}" if signed else f"{v:.1%}")


_SEED: dict | None = None
EXIT_WORDS = {"stop": "stop-loss", "stop (gap)": "stop-loss (gap down)", "trailing stop": "trailing stop",
              "target 1": "Target 1", "target 2": "Target 2", "time exit": "day-45 time exit",
              "max hold": "max holding time", "rank exit": "dropped out of the top ranks"}


def _seed_record(key: str, sym: str) -> dict | None:
    """Per-stock records exported from the full-history local copy (seed/stock_records.json); a fresh cloud
    server keeps too little history to replay 2021 onwards itself."""
    global _SEED
    if _SEED is None:
        from .config import SEED_DIR
        path = SEED_DIR / "stock_records.json"
        try:
            _SEED = json.loads(path.read_text(encoding="utf8")).get("records", {}) if path.exists() else {}
        except (OSError, ValueError):
            _SEED = {}
    rec = _SEED.get(key, {}).get(sym)
    return dict(rec, symbol=sym, strategy=key, source="seed") if rec else None


def stock_history(strat, p, sym: str, end: str | None = None) -> dict | None:
    """The strategy's past record on this one stock: every earlier buy signal, traded by the same rules.
    Uses the longer of the live replay and the exported record (a cloud server holds ~1.5 years)."""
    from . import backtest, store
    from .market import compute_indicators, load_panel
    try:
        # the daily scan loads ~1.5 years; replay on all saved history when the database holds more
        first = store.q1("SELECT MIN(date) d FROM sync_log WHERE kind='bhav' AND status='ok'")["d"]
        if first and first < backtest.FIRST_TRADABLE and str(p.dates[0].date()) > backtest.FIRST_TRADABLE:
            p = load_panel(symbols=list(p.close.columns), start=first, end=end or str(p.dates[-1].date()))
            compute_indicators(p)
        rec = dict(backtest.stock_record(strat, p, sym, end=end), source="replay")
    except Exception:  # never let the record block a pick
        rec = None
    seed = _seed_record(strat.key, sym)
    if seed and (rec is None or (seed["since"] < rec["since"] and (end is None or seed["until"] <= end))):
        rec = seed
    return rec


def history_line(h: dict | None, name: str) -> str | None:
    if not h:
        return None
    since = date.fromisoformat(h["since"]).strftime("%b %Y")
    if not h["trades"]:
        return (f"Past record on {name}: this strategy has not bought it since {since}, so there is no track "
                f"record for this stock; only the strategy's overall record applies.")
    line = f"Past record on {name}: since {since} this strategy bought it {h['trades']} time{'s' if h['trades'] != 1 else ''}"
    parts = []
    if h["wins"]:
        parts.append(f"{h['wins']} won (avg {h['avg_gain']:+.1%})")
    if h["losses"]:
        parts.append(f"{h['losses']} lost (avg {h['avg_loss']:+.1%})")
    line += ": " + " and ".join(parts) + f", {h['avg_ret']:+.1%} per trade on average after costs."
    if h["trades"] < 5:
        line += " That is only a few trades, so treat it as a hint, not proof."
    return line


def _ok(group: str, rule: str, value: str, ok: bool | None) -> dict:
    return {"group": group, "rule": rule, "value": value, "ok": ok}


# ---------------------------------------------------------------- strategy in plain words
STRATEGY_SUMMARY = {
    "S1": "Monthly momentum: hold the 10 strongest trending stocks and swap them once a month.",
    "S2": "Breakout: buy a strong stock the day it closes at a new 52-week high on heavy volume.",
    "S3": "Pullback in an uptrend: buy a strong stock after a short 2-3 day dip, expecting the uptrend to resume.",
}

_FIND = (f"Find: liquid stocks (median daily trade at least Rs {MIN_MEDIAN_TURNOVER_CR:.0f} cr, price at least "
         f"Rs {MIN_PRICE:.0f}) in an uptrend: above the 50- and 200-day averages, within "
         f"{1 - NEAR_52W_HIGH:.0%} of the 52-week high, and not more than {MAX_ABOVE_50DMA:.0%} above the 50-day average.")
_TRIGGER = {
    "S1": "Trigger: ranks in the top 10 by 6/12-month momentum (adjusted for volatility) on the last trading day of the month.",
    "S2": "Trigger: closes at or above its previous 52-week high, on at least 1.5x its 20-day average volume, in a green candle.",
    "S3": "Trigger: the 50-day average is above the 200-day, the 3-month return is positive, RSI(2) falls below 10 "
          "(oversold for a few days), and the price is within 1 ATR of its 20-day average.",
}
_FILTER = {
    "rs": "Extra filter: the stock beat the Nifty 500 over both 3 and 6 months.",
    "deliv": "Extra filter: delivery % at least 1.2x its 20-day average.",
    "sector": "Extra filter: the stock's industry is in the top third by 3-month return.",
}
_BUY = (f"Buy: the next morning at the open, if it opens at or below the no-chase price (signal close + "
        f"{CHASE_ATR:g} ATR); otherwise a limit order at the top of the buy zone.")
_EXIT = (f"Exit: stop-loss {STOP_ATR:g} ATR below the signal close. Sell a third at Target 1 ({TARGET1_R:g}x the risk) "
         f"and move the stop to the buy price; sell another third at Target 2 ({TARGET2_R:g}x); trail the rest "
         f"{TRAIL_ATR:g} ATR below the highest close. Exit on day {TIME_EXIT_DAYS} if Target 1 is not reached.")
_SIZE = (f"Size: risk {RISK_PER_TRADE:.2%} of capital per trade (half size when the market is mixed), at most "
         f"{MAX_OPEN_POSITIONS} open trades and {MAX_SECTOR_POSITIONS} per industry.")


def strategy_block(strat, stats: dict | None) -> dict:
    st = stats or {}
    how = [_FIND, _TRIGGER.get(strat.key[:2], strat.description)]
    how += [_FILTER[f] for f in strat.filters if f in _FILTER]
    how += [_BUY, _EXIT, _SIZE]
    tested = None
    if st.get("trades"):
        tested = {k: st.get(k) for k in ("trades", "win_rate", "expectancy", "cagr_after_cost_tax", "bench_cagr",
                                         "max_drawdown", "period")}
    return {"key": strat.key, "name": strat.name,
            "summary": STRATEGY_SUMMARY.get(strat.key[:2], strat.description), "how": how, "tested": tested}


# ---------------------------------------------------------------- conditions with actual values
def conditions(strat, row: dict, regime: dict, caps: dict | None, industry: str, company: dict | None,
               blocked: list[str] | None = None) -> list[dict]:
    """company None = company checks not run (shown as not checked). blocked = the checks' block reasons."""
    c, s20, s50, s200, atr = row["close"], row.get("sma20"), row.get("sma50"), row.get("sma200"), row.get("atr")
    out: list[dict] = []
    g = "Liquid stock in an uptrend"
    to = row.get("med_turnover")
    out.append(_ok(g, f"Median daily trade at least Rs {MIN_MEDIAN_TURNOVER_CR:.0f} cr",
                   "-" if to is None else f"Rs {to:,.0f} cr", None if to is None else to >= MIN_MEDIAN_TURNOVER_CR))
    rc = row.get("raw_close", c)
    out.append(_ok(g, f"Price at least Rs {MIN_PRICE:.0f}", _rs(rc), rc >= MIN_PRICE))
    if s200:
        out.append(_ok(g, "Price above the 200-day average", f"{_rs(c)} vs {_rs(s200)}", c > s200))
    if s50:
        out.append(_ok(g, "Price above the 50-day average", f"{_rs(c)} vs {_rs(s50)}", c > s50))
    hi = row.get("hi252")
    if hi:
        out.append(_ok(g, f"Within {1 - NEAR_52W_HIGH:.0%} of the 52-week high",
                       f"{c / hi - 1:+.1%} from {_rs(hi)}", c >= NEAR_52W_HIGH * hi))
    if s50:
        out.append(_ok(g, f"Not more than {MAX_ABOVE_50DMA:.0%} above the 50-day average (don't chase)",
                       f"{c / s50 - 1:+.1%}", c <= (1 + MAX_ABOVE_50DMA) * s50))

    g = f"Buy signal: {strat.name}"
    k = strat.key[:2]
    if k == "S3":
        if s50 and s200:
            out.append(_ok(g, "50-day average above the 200-day (strong uptrend)", f"{_rs(s50)} vs {_rs(s200)}", s50 > s200))
        r63 = row.get("ret63")
        out.append(_ok(g, "3-month return positive", _pct(r63), None if r63 is None else r63 > 0))
        r2 = row.get("rsi2")
        out.append(_ok(g, "RSI(2) below 10 (a short, sharp dip)", "-" if r2 is None else f"{r2:.1f}",
                       None if r2 is None else r2 < 10))
        if s20 and atr:
            dist = abs(c - s20) / atr
            out.append(_ok(g, "Price within 1 ATR of the 20-day average (dip, not a breakdown)",
                           f"{dist:.2f} ATR from {_rs(s20)}", dist <= 1.0))
    elif k == "S2":
        hp = row.get("hi252_prev")
        if hp:
            out.append(_ok(g, "Close at or above the previous 52-week high", f"{_rs(c)} vs {_rs(hp)}", c >= hp))
        vr = row.get("vol_ratio")
        out.append(_ok(g, "Volume at least 1.5x its 20-day average", "-" if vr is None else f"{vr:.1f}x",
                       None if vr is None else vr >= 1.5))
        op = row.get("open")
        if op:
            out.append(_ok(g, "Green candle (close above open)", f"open {_rs(op)}, close {_rs(c)}", c > op))
    elif k == "S1":
        ms = row.get("mom_score")
        out.append(_ok(g, "Top 10 by momentum score at month end", "-" if ms is None else f"score {ms:.2f}", True))
    if "rs" in strat.filters:
        a, b = row.get("rs63"), row.get("rs126")
        out.append(_ok(g, "Beat the Nifty 500 over 3 and 6 months", f"{_pct(a)} / {_pct(b)}",
                       None if a is None or b is None else (a > 0 and b > 0)))
    if "deliv" in strat.filters:
        dr = row.get("deliv_ratio")
        out.append(_ok(g, "Delivery % at least 1.2x its 20-day average", "-" if dr is None else f"{dr:.2f}x",
                       None if dr is None else dr >= 1.2))
    if "sector" in strat.filters:
        sr = row.get("sector_rank")
        out.append(_ok(g, "Industry in the top third by 3-month return", "-" if sr is None else f"{sr:.0%} percentile",
                       None if sr is None else sr >= 2 / 3))

    g = "Market and portfolio"
    st = regime.get("state")
    out.append(_ok(g, "Market regime allows new trades (Nifty 500 trend and breadth)",
                   f"{st}, breadth {regime.get('breadth', 0):.0%}"
                   + (f"; size {REGIME_PARTIAL_SIZE:.0%}" if st == "PARTIAL" else ""), st in ("ON", "PARTIAL")))
    if caps:
        n = caps.get("open_or_planned", 0)
        out.append(_ok(g, f"Fewer than {MAX_OPEN_POSITIONS} open trades", f"{n} open or planned", n < MAX_OPEN_POSITIONS))
        e = caps.get("entries_this_month", 0)
        out.append(_ok(g, f"Fewer than {MAX_NEW_ENTRIES_PER_MONTH} new trades this month", f"{e} so far",
                       e < MAX_NEW_ENTRIES_PER_MONTH))
        sc = (caps.get("sector_counts") or {}).get(industry, 0)
        out.append(_ok(g, f"Fewer than {MAX_SECTOR_POSITIONS} trades in its industry", f"{sc} in {industry}",
                       sc < MAX_SECTOR_POSITIONS))

    g = "Company checks"
    if company is None:
        out.append(_ok(g, "NSE surveillance, F&O ban, filings, results date and profit", "not checked", None))
        return out
    blocked = blocked or []
    res_blocks = [b for b in blocked if "Results board meeting" in b]
    other = [b for b in blocked if b not in res_blocks and not b.startswith(("Loss-making", "Profit down"))]
    out.append(_ok(g, "Not under NSE surveillance (ASM/GSM) or an F&O ban, no red-flag filing",
                   "; ".join(other) or "clear", not other))
    out.append(_ok(g, f"No results board meeting in the next {RESULTS_BLACKOUT_DAYS} days",
                   "; ".join(res_blocks) or "none found", not res_blocks))
    res = (company or {}).get("results") or {}
    yoy = res.get("pat_yoy")
    pat = (res.get("current") or {}).get("pat")
    if yoy is not None:
        out.append(_ok(g, "Profitable, and quarterly profit not down more than 25% vs a year ago",
                       f"profit {yoy:+.0%} vs a year ago", yoy >= -0.25 and (pat is None or pat >= 0)))
    elif pat is not None:
        out.append(_ok(g, "Latest quarter profitable", "profitable", pat >= 0))
    else:
        out.append(_ok(g, "Latest quarter profitable", "results could not be read", None))
    return out


# ---------------------------------------------------------------- why this stock
def reasons(strat, row: dict, name: str, rank: int | None, n_signals: int, skipped: list[str],
            stats: dict | None, history: dict | None = None) -> list[str]:
    c, s20, s50, s200 = row["close"], row.get("sma20"), row.get("sma50"), row.get("sma200")
    k = strat.key[:2]
    out = []
    trend = f"{name} is in an uptrend: {_rs(c)} is above its 50-day ({_rs(s50)}) and 200-day ({_rs(s200)}) averages"
    if row.get("ret63") is not None:
        trend += f", and it is {row['ret63']:+.0%} over 3 months"
    out.append(trend + ".")
    if k == "S3":
        r2 = row.get("rsi2")
        out.append(f"It just had a short dip: RSI(2) is {r2:.1f} (below 10 means a few days of selling), and the price "
                   f"is back near its 20-day average ({_rs(s20)}). The strategy buys this dip, expecting the uptrend "
                   "to carry on." if r2 is not None else
                   f"It just had a short dip back to its 20-day average ({_rs(s20)}).")
    elif k == "S2":
        out.append(f"It closed at a new 52-week high (previous high {_rs(row.get('hi252_prev'))}) on "
                   f"{row.get('vol_ratio') or 0:.1f}x its usual volume: buyers are pushing it into new ground.")
    elif k == "S1":
        out.append("It is one of the 10 strongest stocks by 6/12-month momentum, adjusted for volatility.")
    if "rs" in strat.filters and row.get("rs63") is not None:
        out.append(f"It has beaten the Nifty 500 by {row['rs63']:+.0%} over 3 months.")
    if rank and n_signals > 1:
        line = f"It ranked #{rank} by momentum of the {n_signals} stocks that gave a buy signal today"
        line += (f"; ahead of it, {', '.join(skipped)}." if skipped else ", so it was picked first.")
        out.append(line)
    elif n_signals == 1:
        out.append("It was the only stock that gave a buy signal today.")
    hl = history_line(history, name)
    if hl:
        out.append(hl)
    st = stats or {}
    if st.get("trades") and st.get("win_rate") is not None:
        out.append(f"Tested on 2021-2026 NSE data, this strategy won {st['win_rate']:.0%} of {st['trades']} trades, "
                   f"{st.get('expectancy') or 0:+.1%} per trade on average after costs. Past results don't guarantee this one.")
    return out


def build(strat, row: dict, name: str, industry: str, regime: dict, caps: dict | None, company: dict | None,
          stats: dict | None, rank: int | None = None, n_signals: int = 0, skipped: list[str] | None = None,
          blocked: list[str] | None = None, history: dict | None = None) -> dict:
    conds = conditions(strat, row, regime, caps, industry, company, blocked)
    return {"strategy": strategy_block(strat, stats),
            "reasons": reasons(strat, row, name, rank, n_signals, skipped or [], stats, history),
            "history": history,
            "conditions": conds,
            "met": sum(1 for x in conds if x["ok"]), "total": len(conds),
            "regime_note": (f"Market breadth {regime.get('breadth', 0):.0%} vs {BREADTH_ON:.0%} needed for full size."
                            if regime.get("state") == "PARTIAL" else None)}
