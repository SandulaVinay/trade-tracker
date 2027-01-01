"""Chat: rule-based commands (always available) + optional free LLM for free-form questions."""
from __future__ import annotations

import json
import re

from . import analysis, explain, live, llm, pdf, signals, store, tracker, verdict

HELP = """Things you can ask (commands work with or without a leading "/", and "/" shows this menu):
- "today" or "pick" - today's pick (or why there is none)
- "ABDL now" or "buy ABDL?" - live check in market hours: buy now, wait, or skip, by the plan's rules
- "ABDL 812" - the same check for a price you see in your broker app
- "live" - live check for the shares you hold
- "TCS", "analyse TCS" / "check Tata Motors" - full trade-setup verdict for any NSE stock
- "pdf TCS" or "pdf today" - generate a PDF report with sources
- "holdings" / "open calls" - open and planned calls
- "average" - positions down from entry and whether averaging is allowed
- "upcoming" - stocks within 3% of a 52-week-high breakout
- "regime" - market health
- "watch TCS" / "unwatch TCS" - manage your watchlist
- "bought 12 at 1450" / "sold 12 at 1500" / "average 12 at 1400" - log actions on call #12
- "skip 12 because price ran away" - skip planned call #12 and say why
- "skipped" - your skipped trades and whether skipping saved or cost you money
- "strategy" - backtest results and the active strategy
- "help" - this menu; type "/" in the chat box to see all commands"""


def _fmt_skipped(sk: dict) -> str:
    if not sk["items"]:
        return "You haven't skipped any trades yet."
    total = sk["pnl_closed"] + sk["pnl_open"]
    lines = [f"Skipped {sk['skipped']}: would have won {sk['would_win']}, lost {sk['would_lose']}, "
             f"{sk['still_open']} still open, {sk['not_filled']} would not have been bought."]
    if sk["would_win"] + sk["would_lose"] + sk["still_open"]:
        lines.append(f"If you had taken them: Rs {total:+,.0f}. "
                     + ("Skipping has cost you that profit." if total > 0 else
                        "Skipping has saved you that loss." if total < 0 else "No difference so far."))
    for g in sk["by_reason"]:
        lines.append(f"- {g['reason']}: {g['count']} trades, {g['wins']} won / {g['losses']} lost"
                     + (f" / {g['open']} still open" if g["open"] else "") + f", Rs {g['pnl']:+,.0f}")
    for x in sk["items"][:8]:
        w = x["whatif"]
        res = (f"Rs {w['pnl']:+,.0f} ({w['ret']:+.1%})" + (" so far" if w["status"] == "open" else "")
               if w.get("status") in ("closed", "open") else
               "would not have been bought" if w.get("status") == "not_filled" else "checking after the next close")
        lines.append(f"#{x['id']} {x['symbol']} ({x['signal_date']}): {res}. Reason: {x['reason'] or '-'}")
    return "\n".join(lines)


def _fmt_plan(plan: dict) -> str:
    p = plan
    pos = p["position"]
    lines = [f"{p['name']} ({p['symbol']}) - {p['strategy_name']} | NSE close {p.get('data_date')}",
             f"Buy zone Rs {p['buy_zone'][0]}-{p['buy_zone'][1]} | don't chase above Rs {p['no_chase_above']}",
             f"Stop Rs {p['stop']} ({p['stop_reason']})",
             f"T1 Rs {p['target1']} (~{p.get('t1_days_median') or '-'} sessions median) | T2 Rs {p['target2']} (~{p.get('t2_days_median') or '-'} sessions)",
             f"Size {pos['qty']} shares (Rs {pos['value']:,}, {pos['pct_capital']}% of capital), max loss Rs {pos['max_loss']:,}"]
    ex = p.get("explain") or {}
    if ex:
        st = ex.get("strategy") or {}
        lines += ["", f"Strategy: {st.get('name')} ({st.get('key')}) - {st.get('summary', '')}"]
        lines += ["Why this stock:"] + [f"- {w}" for w in ex.get("reasons", [])]
        h = ex.get("history") or {}
        if h.get("trades"):
            lines += [f"Past trades in {p['symbol']} (same strategy, since {h['since'][:7]}): bought {h['trades']} times, "
                      f"won {h['wins']}" + (f" (avg {h['avg_gain']:+.1%})" if h["wins"] else "")
                      + f", lost {h['losses']}" + (f" (avg {h['avg_loss']:+.1%})" if h["losses"] else "")
                      + f"; {h['avg_ret']:+.1%} per trade on average."]
            lines += [f"  {t['entry_date']} -> {t['exit_date']}: {t['ret']:+.1%} ({explain.EXIT_WORDS.get(t['reason'], t['reason'])})"
                      for t in h.get("recent", [])[:3]]
        elif h:
            lines += [f"Past trades in {p['symbol']}: none since {h['since'][:7]} with this strategy."]
        lines += [f"Buy conditions ({ex.get('met')} of {ex.get('total')} met):"]
        lines += [f"{'[ok]' if c['ok'] else '[x]' if c['ok'] is False else '[?]'} {c['rule']}: {c['value']}"
                  for c in ex.get("conditions", [])]
    else:
        lines += ["Why: " + " ".join(p.get("why", []))]
    comp = p.get("company") or {}
    if comp.get("warnings"):
        lines.append("Warnings: " + "; ".join(comp["warnings"]))
    if p.get("blocked"):
        lines.append("BLOCKED: " + "; ".join(p["blocked"]))
    return "\n".join(lines)


def _log(role, text, attachment=None):
    with store.tx() as c:
        c.execute("INSERT INTO chat (at, role, text, attachment) VALUES (?,?,?,?)",
                  (store.now_ist().isoformat(), role, text, attachment))


def handle(msg: str) -> dict:
    _log("user", msg)
    out = _route(msg.strip())
    _log("assistant", out["text"], out.get("pdf"))
    return out


def _verdict_reply(sym: str, a: dict, narrative: bool = False) -> dict:
    a = dict(a)
    a["fetched_at"] = store.now_ist().isoformat()
    call = store.q1("SELECT * FROM calls WHERE symbol=? AND status='open' ORDER BY id DESC LIMIT 1", (sym,))
    if call:
        a["call"] = call
        a["call_events"] = store.q("SELECT * FROM call_events WHERE call_id=? ORDER BY id", (call["id"],))
    v = verdict.verdict(a)
    text = v["text"]
    if narrative and llm.enabled():
        ctx = {"verdict": {k: v[k] for k in ("verdict", "horizon", "expected_duration", "reasons", "entry_zone",
                                             "stop", "targets", "trend", "fundamentals", "news", "data_missing")},
               "analysis": {k: a.get(k) for k in ("symbol", "data_date", "signals_fired", "passes_base", "regime")}}
        r = llm.ask("Explain this rule-based verdict in plain language. Do not change the verdict or invent numbers.", ctx)
        if r.get("ok") and not llm.verify_numbers(r.get("text", ""), json.dumps(ctx, default=str)):
            extra = "AI narrative (the verdict above is rules-only): " + r["text"]
        else:
            extra = f"AI narrative not shown: {r.get('reason', 'number check failed')}"
        if text.endswith(verdict.DISCLAIMER):
            text = text[:-len(verdict.DISCLAIMER)].rstrip() + "\n\n" + extra + "\n\n" + verdict.DISCLAIMER
        else:
            text += "\n\n" + extra
    return {"text": text, "analysis": a, "verdict": v}


def _route(m: str) -> dict:
    m = m.strip()
    if m.startswith("/"):
        m = m[1:].strip()
    if not m:
        return {"text": HELP}
    low = m.lower()
    if low in ("help", "?", "hi", "hello"):
        return {"text": HELP}
    sk = re.match(r"^skip\s+#?(\d+)\b\s*(?:because\b|:|-)?\s*(.*)$", m, re.I)
    if sk:
        cid, reason = int(sk.group(1)), sk.group(2).strip()
        if not reason:
            return {"text": f"Why are you skipping #{cid}? For example: \"skip {cid} because the price ran away\". "
                            "The app follows skipped trades to show whether skipping saved you money."}
        try:
            c = tracker.manual(cid, "cancel", None, reason=reason)
        except ValueError as e:
            return {"text": f"Could not skip #{cid}: {e}."}
        return {"text": f"Skipped {c['symbol']} (#{c['id']}). Reason saved: {c['skip_reason']}. The app works out after "
                        "each NSE close how it would have done; ask \"skipped\" to see it."}
    if low in ("skipped", "skips", "skipped trades", "my skips"):
        return {"text": _fmt_skipped(tracker.skipped_summary())}
    mm = re.match(r"^(bought|sold|averaged|average|avg)\s+#?(\d+)\s+(?:at|@)\s*([\d.]+)(?:\s+(?:qty\s*)?(\d+))?", low)
    if mm:
        act = {"bought": "buy", "sold": "sell", "avg": "average", "averaged": "average"}.get(mm.group(1), mm.group(1))
        try:
            c = tracker.manual(int(mm.group(2)), act, float(mm.group(3)), int(mm.group(4)) if mm.group(4) else None)
            return {"text": f"Logged {act} on call #{c['id']} {c['symbol']}: status {c['status']}, qty open {c['qty_open']}, "
                            f"avg price Rs {c['entry_price']}, stop Rs {c['stop']}."}
        except ValueError as e:
            return {"text": f"Not done: {e}"}
    if low.startswith("pdf"):
        rest = m[3:].strip()
        if rest.lower() in ("", "today", "pick"):
            sc = signals.latest_scan()
            if not sc or sc.get("status") != "pick":
                return {"text": "No pick in the latest scan, so there is no pick PDF. Try 'pdf TCS' for any stock."}
            f = pdf.plan_pdf(sc["pick"], sc)
            return {"text": f"PDF ready for {sc['pick']['symbol']}.", "pdf": f}
        sym = analysis.resolve_symbol(rest)
        if not sym:
            return {"text": f"Could not find '{rest}' in NSE data."}
        a = analysis.analyse(sym)
        if a.get("error"):
            return {"text": a["error"]}
        f = pdf.plan_pdf(a["plan"], {"regime": a["regime"], "strategy": _strategy_block()},
                         title=f"{a['plan']['name']} ({sym}) - analysis")
        return {"text": f"PDF ready for {sym}.", "pdf": f}
    mm = re.match(r"^(analy[sz]e|check|plan for|plan)\s+(.+)$", low)
    if mm:
        sym = analysis.resolve_symbol(m[len(mm.group(1)):].strip())
        if not sym:
            return {"text": "Stock not found in NSE data."}
        a = analysis.analyse(sym)
        if a.get("error"):
            return {"text": a["error"]}
        return _verdict_reply(sym, a, narrative=True)
    live_reply = _live_route(low)
    if live_reply:
        return live_reply
    if low in ("today", "pick", "today's pick", "todays pick"):
        sc = signals.latest_scan()
        if not sc:
            return {"text": "No scan yet. Use 'Run scan' on the Today tab."}
        if sc.get("status") == "pick":
            return {"text": _fmt_plan(sc["pick"])}
        return {"text": sc.get("message", "No pick.")}
    if low in ("holdings", "open calls", "calls", "positions"):
        rows = store.q("SELECT id,symbol,status,qty_open,entry_price,stop,last_price FROM calls WHERE status IN ('planned','open') ORDER BY id")
        if not rows:
            return {"text": "No open or planned calls."}
        return {"text": "\n".join(f"#{r['id']} {r['symbol']} {r['status']} qty {r['qty_open'] or 0} entry {r['entry_price'] or '-'} "
                                  f"stop {r['stop']} last {r['last_price'] or '-'}" for r in rows)}
    if low in ("average", "to average", "averaging"):
        rows = tracker.to_average()
        mine = [f"{p['symbol']}: {p['check']['add']}" for p in tracker.positions() if p["check"] and p["status"] == "open"]
        if mine:
            return {"text": "\n".join([f"#{r['id']} {r['symbol']}: {r['cause']} -> " + ("one tranche allowed" if r["average_ok"] else "do not average")
                                       for r in rows] + mine)}
        if not rows:
            return {"text": "No open position is more than 5% below entry."}
        return {"text": "\n".join(f"#{r['id']} {r['symbol']}: {r['cause']} -> "
                                  f"{'one tranche allowed' if r['average_ok'] else 'do not average'}" for r in rows)}
    if low in ("upcoming",):
        sc = signals.latest_scan() or {}
        up = sc.get("upcoming", [])
        return {"text": "\n".join(f"{u['symbol']}: Rs {u['close']} vs 52w high Rs {u['hi252']} ({u['gap_pct']}% away)" for u in up) or "None."}
    if low in ("regime", "market"):
        sc = signals.latest_scan() or {}
        r = sc.get("regime")
        if not r:
            return {"text": sc.get("message", "No scan yet.")}
        return {"text": f"Regime {r['state']} on {r['date']}: Nifty 500 {r['index']:.2f} vs 200-DMA {r['index_200dma']:.2f}, "
                        f"breadth {r['breadth']:.0%}. Size multiplier {r['size_mult']}."}
    mm = re.match(r"^(watch|unwatch)\s+(.+)$", low)
    if mm:
        sym = analysis.resolve_symbol(m[len(mm.group(1)):].strip())
        if not sym:
            return {"text": "Stock not found."}
        with store.tx() as c:
            if mm.group(1) == "watch":
                c.execute("INSERT OR REPLACE INTO watchlist VALUES (?,?,?,?)", (sym, store.now_ist().isoformat(), "manual", ""))
            else:
                c.execute("DELETE FROM watchlist WHERE symbol=?", (sym,))
        return {"text": f"{'Added' if mm.group(1) == 'watch' else 'Removed'} {sym}."}
    if low in ("strategy", "backtest", "strategies"):
        b = _strategy_block()
        s = b.get("stats", {})
        return {"text": f"Active: {b['name']} ({b['key']}). Win rate {s.get('win_rate', 0):.0%}, expectancy {s.get('expectancy', 0):.2%}/trade, "
                        f"max DD {s.get('max_drawdown', 0):.0%}, CAGR after cost+tax {s.get('cagr_after_cost_tax') or 0:.1%} "
                        f"vs Nifty 500 {s.get('bench_cagr') or 0:.1%}. See the Strategy Lab tab." if s else "No backtest yet."}
    sym = analysis.resolve_symbol(m)
    if sym:
        a = analysis.analyse(sym)
        if a.get("error"):
            return {"text": a["error"]}
        return _verdict_reply(sym, a)
    if llm.enabled():
        sc = signals.latest_scan() or {}
        ctx = {"latest_scan": {k: sc.get(k) for k in ("status", "message", "regime", "pick", "strategy", "upcoming")},
               "open_calls": store.q("SELECT id,symbol,status,entry_price,stop,last_price,qty_open FROM calls WHERE status IN ('open','planned')")}
        r = llm.ask(m, ctx)
        if r["ok"]:
            return {"text": r["text"]}
        return {"text": f"I could not give a verified answer ({r['reason']}).\n\n{HELP}"}
    return {"text": "I didn't recognise that. Type '/' for commands, or try a stock symbol. " + HELP}


_PRICE = r"(?:rs\.?\s*|\u20b9\s*)?(\d+(?:\.\d+)?)"
_LIVE_PATTERNS = [
    re.compile(r"^(?:(?:should|can) i buy|buy|now|live)\s+([a-z0-9&-]+)(?:\s+(?:at|@)\s*" + _PRICE + r")?\s*\??$"),
    re.compile(r"^([a-z0-9&-]+)\s+(?:now|live)\s*\??$"),
    re.compile(r"^([a-z0-9&-]+)\s+(?:(?:at|@)\s*)?" + _PRICE + r"\s*\??$"),
]


def _live_route(low: str) -> dict | None:
    """Live buy/wait/skip check. Returns None when the message is not a live-check request."""
    if low in ("live", "now", "live check"):
        res = live.check_all()
        if not res["items"]:
            return {"text": "You hold no shares to check. For a pick you have not bought yet, type its name and price, e.g. ABDL 812."}
        return {"text": "\n\n".join(live.chat_text(d) for d in res["items"]), "live": res}
    for pat in _LIVE_PATTERNS:
        mm = pat.match(low)
        if mm:
            sym = analysis.resolve_symbol(mm.group(1))
            if not sym:
                return None
            price = float(mm.group(2)) if mm.lastindex and mm.lastindex >= 2 and mm.group(2) else None
            d = live.check(sym, price)
            return {"text": live.chat_text(d), "live": d}
    return None


def _strategy_block() -> dict:
    from .strategies import BY_KEY
    key, m = signals.active_strategy()
    return {"key": key, "name": BY_KEY[key].name, "stats": (m or {}).get("full", {}),
            "recent": (m or {}).get("recent", {}), "early": (m or {}).get("early", {})}
