"""End-to-end API + tracker tests on a synthetic, offline database (run: python -m pytest -q tests).

Nothing here touches the network or the real data/ folder:
  - TT_DATA_DIR points at a fresh temp dir before anything from tt is imported;
  - every NSE client method, news fetcher, holiday/F&O/market-fact lookup and the LLM are stubbed;
  - a socket guard refuses any non-loopback connection as a last line of defence.
"""
import json
import math
import os
import socket
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

_REPO_DATA = (Path(__file__).resolve().parent.parent / "data").resolve()
if "tt.config" not in sys.modules:
    os.environ["TT_DATA_DIR"] = tempfile.mkdtemp(prefix="tt_api_test_")
os.environ["TT_NO_SCHEDULER"] = "1"
os.environ["TT_LLM_PROVIDER"] = ""

from tt import config  # noqa: E402

_DATA = Path(config.DATA_DIR).resolve()
if _DATA == _REPO_DATA or not str(_DATA).lower().startswith(str(Path(tempfile.gettempdir()).resolve()).lower()):
    pytest.skip(f"tt.config.DATA_DIR={_DATA} is not a temp dir; refusing to run API tests", allow_module_level=True)

import pandas as pd  # noqa: E402
import requests  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tt import costs, holdings, live, llm, news, nse, signals, store, strategies, tracker, tradeplan  # noqa: E402
from tt import pdf as pdfmod  # noqa: E402
from tt.app import app  # noqa: E402
from tt.confidence import Fact  # noqa: E402

# ---------------------------------------------------------------- synthetic market
HOLIDAYS = {date(2026, 10, 2), date(2026, 11, 24)}
END = date(2026, 10, 30)                    # last seeded session (a Friday, also a month end)
FROZEN_NOW = datetime(2026, 10, 30, 19, 0, tzinfo=config.IST)   # after the 18:00 bhavcopy cut-off
N_SESSIONS = 300
SYMS = {  # symbol: (name, industry, close on END)
    "AAA": ("Alpha Tech Ltd", "Information Technology", 100.0),
    "BBB": ("Beta Software Ltd", "Information Technology", 200.0),
    "CCC": ("Gamma Bank Ltd", "Financial Services", 300.0),
    "DDD": ("Delta Finance Ltd", "Financial Services", 150.0),
    "EEE": ("Epsilon Pharma Ltd", "Healthcare", 80.0),   # breaks out on END -> today's S2 pick
}
BHAV_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{:%d%m%Y}.csv"
INDEX_URL = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{:%d%m%Y}.csv"


class NetworkBlocked(RuntimeError):
    pass


def _blocked(*a, **k):
    raise NetworkBlocked("network access is disabled in tests")


def _is_session(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def _sessions_ending(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if _is_session(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _price_row(sym, d, o, h, l, c, prev, vol):
    return (sym, d.isoformat(), "EQ", o, h, l, c, prev, vol, round(c * vol / 1e5, 2), vol / 500, vol * 0.5, 50.0)


def _log_rows(d: date, n_rows: int):
    ts = FROZEN_NOW.isoformat()
    return [("bhav", d.isoformat(), BHAV_URL.format(d), d.isoformat(), d.isoformat(), ts, "ok", n_rows, ""),
            ("index", d.isoformat(), INDEX_URL.format(d), d.isoformat(), d.isoformat(), ts, "ok", 1, "")]


def _seed():
    days = _sessions_ending(END, N_SESSIONS)
    prices, idx, logs = [], [], []
    for sym, (_name, _ind, last) in SYMS.items():
        prev = None
        for k, d in enumerate(days):
            t = k - (N_SESSIONS - 1)
            c = last * math.exp(0.0015 * t) * (1 + 0.005 * math.sin(t / 3))
            vol = 2e6
            if sym == "EEE" and t == 0:  # 52-week-high breakout on 3x volume, green candle
                o, c, vol = prev * 1.002, prev * 1.05, 6e6
                h, l = c * 1.005, o * 0.995
            else:
                o = prev if prev is not None else c
                h, l = max(o, c) * 1.01, min(o, c) * 0.99
            o, h, l, c = (round(x, 2) for x in (o, h, l, c))
            prices.append(_price_row(sym, d, o, h, l, c, prev if prev is not None else c, vol))
            prev = c
    for k, d in enumerate(days):
        ix = round(20000 * math.exp(0.0008 * (k - N_SESSIONS + 1)), 2)
        idx.append(("Nifty 500", d.isoformat(), ix, ix, ix, ix, None, None, None))
        logs += _log_rows(d, len(SYMS))
    # a rejected file (two-date check failed) to show up in /api/sources
    logs.append(("bhav", "2026-10-02", BHAV_URL.format(date(2026, 10, 2)), "2026-10-02", "2026-10-01",
                 FROZEN_NOW.isoformat(), "date_mismatch", 0, "content dates [2026-10-01]"))
    with store.tx() as c:
        c.executemany("INSERT INTO universe VALUES (?,?,?,?,?,?)",
                      [(s, n, i, f"INE{s}01010", "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
                        FROZEN_NOW.isoformat()) for s, (n, i, _) in SYMS.items()])
        c.executemany("INSERT INTO prices VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", prices)
        c.executemany("INSERT INTO index_prices VALUES (?,?,?,?,?,?,?,?,?)", idx)
        c.executemany("INSERT OR REPLACE INTO sync_log VALUES (?,?,?,?,?,?,?,?,?)", logs)
    store.kv_set("universe_meta", {"url": "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
                                   "fetched_at": FROZEN_NOW.isoformat(), "count": len(SYMS)})


def _last_session() -> str:
    return store.q1("SELECT MAX(date) d FROM prices")["d"]


def _last_close(sym: str) -> float:
    return store.q1("SELECT close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 1", (sym,))["close"]


def add_session(bars: dict | None = None) -> str:
    """Append the next trading session for every symbol (default: +0.1% drift) plus index and sync_log rows."""
    bars = bars or {}
    d = date.fromisoformat(_last_session()) + timedelta(days=1)
    while not _is_session(d):
        d += timedelta(days=1)
    rows = []
    for sym in SYMS:
        prev = _last_close(sym)
        if sym in bars:
            o, h, l, c = bars[sym]
        else:
            c = prev * 1.001
            o, h, l = prev, c * 1.01, prev * 0.99
        o, h, l, c = (round(x, 2) for x in (o, h, l, c))
        assert l <= min(o, c) and h >= max(o, c), (sym, o, h, l, c)
        rows.append(_price_row(sym, d, o, h, l, c, prev, 2e6))
    ix = round(store.q1("SELECT close FROM index_prices WHERE name='Nifty 500' ORDER BY date DESC LIMIT 1")["close"] * 1.001, 2)
    with store.tx() as cx:
        cx.executemany("INSERT INTO prices VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        cx.execute("INSERT INTO index_prices VALUES (?,?,?,?,?,?,?,?,?)", ("Nifty 500", d.isoformat(), ix, ix, ix, ix, None, None, None))
        cx.executemany("INSERT OR REPLACE INTO sync_log VALUES (?,?,?,?,?,?,?,?,?)", _log_rows(d, len(rows)))
    return d.isoformat()


def make_plan(sym: str, atr: float, capital: float = 500_000) -> dict:
    close = _last_close(sym)
    row = {"close": close, "atr": atr, "sma20": close * 0.97, "sma50": close * 0.93, "sma200": close * 0.85,
           "lo20": close * 0.95}
    plan = tradeplan.build(sym, SYMS[sym][0], row, {}, capital, 1.0, "S2", "52-week-high breakout")
    plan["data_date"] = _last_session()
    plan["industry"] = SYMS[sym][1]
    return plan


def _call(cid: int) -> dict:
    return store.q1("SELECT * FROM calls WHERE id=?", (cid,))


def _set_notes(cid: int, flag: dict):
    with store.tx() as cx:
        cx.execute("UPDATE calls SET notes=? WHERE id=?", (json.dumps(flag), cid))


def _event_kinds(cid: int) -> list[str]:
    return [e["kind"] for e in store.q("SELECT kind FROM call_events WHERE call_id=? ORDER BY id", (cid,))]


# ---------------------------------------------------------------- fixtures
def _fake_company_check(symbol, company, today, deep=True, replay=False):
    return {"symbol": symbol, "blocked": False, "block_reasons": [], "warnings": [], "positives": [],
            "results": {}, "shareholding": {}, "facts": [], "surveillance_urls": {}, "results_event": None}


def _fake_cross_check_source(d: date):
    """Second-source (UDiFF) price file for d, built from the seeded bhavcopy closes (agrees exactly)."""
    rows = store.q("SELECT symbol, series, close FROM prices WHERE date=?", (d.isoformat(),))
    df = pd.DataFrame({"TckrSymb": [r["symbol"] for r in rows], "SctySrs": [r["series"] for r in rows],
                       "ClsPric": [r["close"] for r in rows]})
    url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    return nse.Fetched(url, FROZEN_NOW.replace(tzinfo=None), d, d, df)


@pytest.fixture(scope="module", autouse=True)
def offline():
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def _local_only(fn):
        def guard(self, address, *a, **k):
            host = address[0] if isinstance(address, tuple) else address
            if host not in ("127.0.0.1", "::1", "localhost"):
                raise NetworkBlocked(f"connect to {address!r} blocked in tests")
            return fn(self, address, *a, **k)
        return guard

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket.socket, "connect", _local_only(real_connect))
        mp.setattr(socket.socket, "connect_ex", _local_only(real_connect_ex))
        mp.setattr(requests.sessions.Session, "request", _blocked)
        # every NSEClient method (present and future) raises instead of fetching
        for name in dir(nse.NSEClient):
            if not name.startswith("__") and callable(getattr(nse.NSEClient, name)):
                mp.setattr(nse.client, name, _blocked)
        if hasattr(signals, "cross_check_source"):
            mp.setattr(signals, "cross_check_source", _fake_cross_check_source)
        mp.setattr(news, "announcements", lambda symbol, today, days=90: [])
        mp.setattr(news, "company_check", _fake_company_check)
        mp.setattr(news, "surveillance_lists", lambda: {"day": FROZEN_NOW.date().isoformat(), "asm": [], "gsm": [],
                                                        "ban": [], "urls": {}})
        mp.setattr(news, "results_calendar", lambda: {})
        mp.setattr(news, "press_headlines", lambda company, symbol, today: [])
        mp.setattr(news, "latest_results", lambda symbol, as_of=None: {})
        mp.setattr(news, "shareholding", lambda symbol: {})
        mp.setattr(signals, "holidays", lambda: set(HOLIDAYS))
        mp.setattr(signals, "fo_context", lambda symbols, d: {})
        mp.setattr(signals, "market_facts", lambda fr, reg_row, d, flows=True: [])
        mp.setattr(llm, "enabled", lambda: False)
        mp.setattr(store, "now_ist", lambda: FROZEN_NOW)
        _seed()
        scan = signals.run_scan(create_call=False)
        yield {"scan": scan}


@pytest.fixture(scope="module")
def api():
    return TestClient(app)


# ---------------------------------------------------------------- offline guard + scan
def test_network_is_blocked():
    with pytest.raises(NetworkBlocked):
        nse.client.bhavcopy(END)
    with pytest.raises(NetworkBlocked):
        requests.get("https://www.nseindia.com")
    assert Path(config.DB_PATH).resolve().parent == _DATA


def test_daily_scan_on_synthetic_data(offline, api):
    sc = offline["scan"]
    assert sc["freshness"]["fresh"] is True and sc["freshness"]["expected"] == END.isoformat()
    assert sc["regime"]["state"] == "ON" and sc["regime"]["date"] == END.isoformat()
    assert sc["status"] == "pick", (sc.get("message"), sc.get("checked"), sc.get("signals_by_strategy"))
    pick = sc["pick"]
    assert pick["symbol"] == "EEE" and pick["data_date"] == END.isoformat()
    assert pick["stop"] < pick["buy_zone"][0] < pick["buy_zone"][1] < pick["no_chase_above"] < pick["target1"] < pick["target2"]
    assert pick["expiry"]["next_monthly"] == "2026-11-23"   # last Tuesday 24 Nov is a holiday
    assert sc["checked"] == [{"symbol": "EEE", "name": "Epsilon Pharma Ltd", "blocked": False, "block_reasons": [],
                              "warnings": []}]
    # the pick explains itself: strategy, reasons, and every buy condition with its value
    ex = pick["explain"]
    assert ex["strategy"]["key"] == "S2" and ex["strategy"]["how"] and ex["strategy"]["summary"]
    assert ex["reasons"] == pick["why"] and any("52-week high" in w for w in ex["reasons"])
    assert ex["total"] == len(ex["conditions"]) >= 12 and ex["met"] >= ex["total"] - 1
    assert not [c for c in ex["conditions"] if c["ok"] is False], ex["conditions"]   # a pick never fails a rule
    groups = {c["group"] for c in ex["conditions"]}
    assert groups == {"Liquid stock in an uptrend", "Buy signal: 52-week-high breakout", "Market and portfolio",
                      "Company checks"}
    assert all(c["value"] not in (None, "") for c in ex["conditions"])
    h = ex["history"]   # the pick's own record under this strategy, replayed on the saved history
    assert h["symbol"] == "EEE" and h["strategy"] == "S2" and h["trades"] == h["wins"] + h["losses"]
    assert h["until"] == END.isoformat() and any(w.startswith("Past record on") for w in ex["reasons"])
    r = api.get("/api/today").json()
    assert r["status"] == "pick" and r["pick"]["symbol"] == "EEE"
    scans = api.get("/api/scans").json()
    assert scans[0]["data_date"] == END.isoformat() and scans[0]["status"] == "pick"


# ---------------------------------------------------------------- read-only endpoints
def test_status(api):
    r = api.get("/api/status")
    assert r.status_code == 200
    s = r.json()
    latest = store.q1("SELECT MAX(date) d FROM sync_log WHERE kind='bhav' AND status='ok'")["d"]
    assert s["latest_data"] == latest
    assert s["expected_data"] == END.isoformat()
    assert s["fresh"] == (latest == END.isoformat())
    assert s["capital"] == config.DEFAULT_CAPITAL
    assert s["active_strategy"] == "S2"
    assert s["llm"] is False
    assert s["universe"]["count"] == len(SYMS)
    assert s["now_ist"].startswith("2026-10-30T19:00")


def test_sources(api):
    s = api.get("/api/sources").json()
    summ = {(r["kind"], r["status"]): r for r in s["summary"]}
    assert summ[("bhav", "ok")]["n"] >= N_SESSIONS and summ[("index", "ok")]["n"] >= N_SESSIONS
    assert summ[("bhav", "ok")]["first"] == _sessions_ending(END, N_SESSIONS)[0].isoformat()
    assert len(s["recent"]) == 30
    assert [r["date"] for r in s["rejected"]] == ["2026-10-02"]
    assert s["universe"]["count"] == len(SYMS)


def test_search(api):
    assert api.get("/api/search", params={"q": "alpha"}).json() == [{"symbol": "AAA", "name": "Alpha Tech Ltd"}]
    assert [r["symbol"] for r in api.get("/api/search", params={"q": "ccc"}).json()] == ["CCC"]
    found = [r["symbol"] for r in api.get("/api/search", params={"q": "ltd"}).json()]
    assert [s for s in found if s in SYMS] == sorted(SYMS) and found == sorted(found)   # (other test modules may add rows)
    assert api.get("/api/search", params={"q": "zzzz"}).json() == []


def test_watchlist_add_list_delete(api):
    assert api.post("/api/watchlist", json={"symbol": "aaa", "note": "breakout soon"}).json() == {"symbol": "AAA"}
    assert api.post("/api/watchlist", json={"symbol": "Gamma"}).json() == {"symbol": "CCC"}   # resolved by name
    assert api.post("/api/watchlist", json={"symbol": "NOSUCHSTOCK"}).status_code == 404
    w = api.get("/api/watchlist").json()
    rows = {r["symbol"]: r for r in w["manual"]}
    assert set(rows) >= {"AAA", "CCC"}
    a = rows["AAA"]
    assert a["note"] == "breakout soon" and a["name"] == "Alpha Tech Ltd" and a["industry"] == "Information Technology"
    assert a["close"] == _last_close("AAA") and a["date"] == _last_session()
    prev2 = store.q("SELECT close FROM prices WHERE symbol='AAA' ORDER BY date DESC LIMIT 2")
    assert a["chg"] == pytest.approx(prev2[0]["close"] / prev2[1]["close"] - 1)
    assert isinstance(w["upcoming"], list) and isinstance(w["to_average"], list)
    assert "EEE" in w["signals"]["S2"] and w["data_date"] == END.isoformat()
    assert api.delete("/api/watchlist/aaa").json() == {"ok": True}
    assert api.delete("/api/watchlist/CCC").json() == {"ok": True}
    assert {r["symbol"] for r in api.get("/api/watchlist").json()["manual"]}.isdisjoint({"AAA", "CCC"})


def test_summary_shape(api):
    s = api.get("/api/summary").json()
    assert {"closed", "open", "planned"} <= set(s)
    assert all(isinstance(s[k], int) for k in ("closed", "open", "planned"))


# ---------------------------------------------------------------- chat
def _chat(api, msg: str) -> dict:
    r = api.post("/api/chat", json={"message": msg})
    assert r.status_code == 200
    out = r.json()
    assert not out["text"].startswith("Error:"), out["text"]
    return out


def test_chat_commands(api):
    assert "Things you can ask" in _chat(api, "help")["text"]
    h = _chat(api, "holdings")["text"]
    assert h == "No open or planned calls." or h.startswith("#")
    reg = _chat(api, "regime")["text"]
    assert reg.startswith(f"Regime ON on {END.isoformat()}") and "breadth 100%" in reg
    assert _chat(api, "watch BBB")["text"] == "Added BBB."
    assert "BBB" in {r["symbol"] for r in api.get("/api/watchlist").json()["manual"]}
    assert _chat(api, "unwatch beta software")["text"] == "Removed BBB."
    assert _chat(api, "watch NOSUCHSTOCK")["text"] == "Stock not found."
    avg = _chat(api, "average")["text"]
    assert avg == "No open position is more than 5% below entry." or "->" in avg
    assert "Epsilon Pharma Ltd (EEE)" in _chat(api, "today")["text"]
    assert _chat(api, "strategy")["text"] == "No backtest yet."
    assert _chat(api, "upcoming")["text"]
    assert "didn't recognise" in _chat(api, "what is the meaning of life")["text"]
    assert _chat(api, "bought 99999 at 100")["text"].startswith("Not done: call not found")
    hist = api.get("/api/chat").json()
    assert hist[-1]["role"] == "assistant" and hist[-2]["role"] == "user"
    assert hist[-2]["text"] == "bought 99999 at 100"


def test_chat_analyse_and_pdf(api):
    a = _chat(api, "analyse alpha")
    assert a["analysis"]["symbol"] == "AAA" and a["text"].startswith("Alpha Tech Ltd (AAA) - ")
    p = _chat(api, "pdf AAA")
    assert p["pdf"] and (config.REPORTS_DIR / p["pdf"]).exists()
    t = _chat(api, "pdf today")
    assert t["text"] == "PDF ready for EEE." and (config.REPORTS_DIR / t["pdf"]).read_bytes()[:4] == b"%PDF"


# ---------------------------------------------------------------- tracker
def test_tracker_fill_target1_breakeven_then_stop(api):
    sig = _last_session()
    plan = make_plan("AAA", atr=2.0)
    qty = plan["position"]["qty"]
    stop0, t1 = plan["stop"], plan["target1"]
    entry = plan["signal_close"]
    assert qty > 0 and plan["buy_zone"][0] <= entry <= plan["buy_zone"][1] < plan["no_chase_above"]
    # the same plan skipped by the user: its what-if must end exactly like the paper trade below
    skip_id = tracker.create_call(plan, sig)
    tracker.manual(skip_id, "cancel", None, reason="Market looks weak")
    cid = tracker.create_call(plan, sig)
    assert cid and tracker.create_call(plan, sig) is None   # only one active call per symbol
    assert _call(cid)["status"] == "planned"

    # (a) next session opens inside the buy zone -> paper fill at the open
    d1 = add_session({"AAA": (entry, entry + 1, entry - 1, entry + 0.5)})
    assert tracker.update_all(red_flag_check=False)["data_date"] == d1
    c = _call(cid)
    assert (c["status"], c["qty"], c["qty_open"], c["entry_price"], c["entry_date"]) == ("open", qty, qty, entry, d1)
    assert c["stop"] == stop0 and c["t1_done"] == 0 and c["last_date"] == d1 and c["last_price"] == entry + 0.5
    assert c["charges"] == pytest.approx(costs.buy_charges(entry * qty))

    # (b) high reaches Target 1 -> book 1/3 at T1, stop to breakeven
    c1 = entry + 0.5
    d2 = add_session({"AAA": (c1 + 0.5, t1 + 0.5, c1, t1 - 1.5)})
    tracker.update_all(red_flag_check=False)
    booked = max(1, int(round(qty * config.T1_BOOK_FRACTION)))
    c = _call(cid)
    assert c["status"] == "open" and c["t1_done"] == 1
    assert c["qty_open"] == qty - booked
    assert c["stop"] == entry                      # breakeven, not lowered, trail still below entry
    assert c["realized"] == pytest.approx(booked * t1)
    assert _event_kinds(cid) == ["plan", "fill", "target"]
    ev = store.q1("SELECT * FROM call_events WHERE call_id=? AND kind='target'", (cid,))
    assert ev["date"] == d2 and ev["qty"] == booked and ev["price"] == t1

    # (c) later bar trades through the breakeven stop -> rest sold at the stop, call closed
    d3 = add_session({"AAA": (t1 - 2.5, t1 - 2, entry - 0.5, entry + 0.2)})
    tracker.update_all(red_flag_check=False)
    c = _call(cid)
    rest = qty - booked
    realized = booked * t1 + rest * entry
    charges = costs.buy_charges(entry * qty) + costs.sell_charges(booked * t1) + costs.sell_charges(rest * entry)
    assert (c["status"], c["qty_open"], c["exit_date"], c["exit_reason"]) == ("closed", 0, d3, "Trailing stop")
    assert c["last_date"] == d3 and c["last_price"] == pytest.approx(entry + 0.2)  # the closing session, not the bar before
    assert c["exit_price"] == round(realized / qty, 2)
    assert c["realized"] == pytest.approx(realized) and c["charges"] == pytest.approx(charges)
    assert _event_kinds(cid) == ["plan", "fill", "target", "exit"]
    assert store.q1("SELECT qty, price FROM call_events WHERE call_id=? AND kind='exit'", (cid,)) == {"qty": rest, "price": entry}

    # a closed call is not touched again
    before = _call(cid)
    add_session()
    tracker.update_all(red_flag_check=False)
    assert _call(cid) == before and _event_kinds(cid)[-1] == "exit"

    # API views agree with the database
    pnl = round(realized - entry * qty - charges, 2)
    one = api.get(f"/api/calls/{cid}").json()
    assert one["status"] == "closed" and one["qty"] == qty and one["qty_open"] == 0
    assert one["plan"]["stop"] == stop0 and one["plan"]["target1"] == t1
    assert [e["kind"] for e in one["events"]] == ["plan", "fill", "target", "exit"]
    assert [e["date"] for e in one["events"]] == [sig, d1, d2, d3]
    listed = {r["id"]: r for r in api.get("/api/calls", params={"status": "closed"}).json()}
    r = listed[cid]
    assert "plan" not in r and r["plan_summary"]["target1"] == t1 and r["plan_summary"]["buy_zone"] == plan["buy_zone"]
    assert r["pnl"] == pnl and r["ret"] == pytest.approx(pnl / (entry * qty))
    assert r["realized"] == pytest.approx(one["realized"]) and r["charges"] == pytest.approx(one["charges"])
    assert cid in {x["id"] for x in api.get("/api/calls").json()}
    assert cid not in {x["id"] for x in api.get("/api/calls", params={"status": "open,planned"}).json()}
    s = api.get("/api/summary").json()
    closed = store.q("SELECT * FROM calls WHERE status='closed'")
    assert s["closed"] == len(closed)
    assert s["total_pnl"] == pytest.approx(sum(x["realized"] - x["entry_price"] * x["qty"] - x["charges"] for x in closed))
    assert pnl > 0

    # what if you had taken the skipped one? Same rules, same result, and it stops updating once settled
    wi = json.loads(_call(skip_id)["whatif"])
    assert (wi["status"], wi["entry_date"], wi["entry"], wi["exit_date"], wi["reason"]) == ("closed", d1, entry, d3, "Trailing stop")
    assert wi["exit_price"] == c["exit_price"] and wi["pnl"] == pytest.approx(pnl) and wi["t1_hit"] is True
    sk = api.get("/api/skipped").json()
    mine = next(x for x in sk["items"] if x["id"] == skip_id)
    assert mine["reason"] == "Market looks weak" and mine["whatif"]["pnl"] == pytest.approx(pnl)
    assert sk["would_win"] >= 1 and any(g["reason"] == "Market looks weak" and g["wins"] == 1 for g in sk["by_reason"])
    assert api.get(f"/api/calls/{skip_id}").json()["whatif"]["status"] == "closed"
    out = _chat(api, "skipped")["text"]
    assert f"#{skip_id} AAA" in out and "Reason: Market looks weak" in out and "Market looks weak: 1 trades, 1 won" in out
    assert "Skipping has cost you that profit." in out or "Skipping has saved you that loss." in out


def test_skip_by_chat_needs_a_reason(api):
    cid = tracker.create_call(make_plan("CCC", atr=10.0), _last_session())
    assert cid
    ask = _chat(api, f"skip {cid}")["text"]
    assert ask.startswith(f"Why are you skipping #{cid}?") and _call(cid)["status"] == "planned"
    done = _chat(api, f"Skip #{cid} because Results Next Week")["text"]
    assert done.startswith(f"Skipped CCC (#{cid}). Reason saved: Results Next Week.")
    c = _call(cid)
    assert (c["status"], c["skip_reason"]) == ("cancelled", "Results Next Week")
    assert _chat(api, f"skip {cid} because again")["text"].startswith(f"Could not skip #{cid}: only a planned")


def test_plan_expires_after_three_sessions_and_limit_fill():
    sig = _last_session()
    b = make_plan("BBB", atr=4.0)
    e = make_plan("EEE", atr=3.0)
    skip_b = tracker.create_call(b, sig)          # a skipped twin of BBB: its what-if must not fill either
    tracker.manual(skip_b, "cancel", None, reason="Price ran away")
    bid, eid = tracker.create_call(b, sig), tracker.create_call(e, sig)
    bc, nc, hi = b["signal_close"], b["no_chase_above"], b["buy_zone"][1]
    ec = e["signal_close"]
    kinds = []
    for k in range(1, 4):
        # BBB gaps above no-chase and never trades back into the buy zone
        bars = {"BBB": (nc + 2 * k, nc + 2 * k + 1, hi + 1 + k, nc + 2 * k + 0.5)}
        if k == 1:  # EEE opens above no-chase but dips into the zone -> limit fill at buy-zone high
            bars["EEE"] = (e["no_chase_above"] + 1, e["no_chase_above"] + 2, e["buy_zone"][1] - 0.2, ec + 1)
        d = add_session(bars)
        tracker.update_all(red_flag_check=False)
        c = _call(bid)
        kinds.append(c["status"])
        if k < 3:
            assert c["status"] == "planned" and c["last_date"] == d and c["qty"] is None
            assert json.loads(_call(skip_b)["whatif"]) == {"status": "waiting", "qty": b["position"]["qty"], "until": d}
    assert kinds == ["planned", "planned", "expired"]
    c = _call(bid)
    assert c["exit_reason"] == "not filled within 3 sessions" and c["qty"] is None
    wi = json.loads(_call(skip_b)["whatif"])
    assert wi["status"] == "not_filled" and wi["until"] == d
    assert _event_kinds(bid) == ["plan", "expired"]
    assert store.q1("SELECT date FROM call_events WHERE call_id=? AND kind='expired'", (bid,))["date"] == d
    assert bc < nc
    # expired call stays expired
    add_session()
    tracker.update_all(red_flag_check=False)
    assert _call(bid)["status"] == "expired" and _event_kinds(bid) == ["plan", "expired"]

    f = _call(eid)
    assert f["status"] == "open" and f["entry_price"] == e["buy_zone"][1] and f["qty"] == e["position"]["qty"]
    tracker.manual(eid, "sell", _last_close("EEE"), d=_last_session())
    assert _call(eid)["status"] == "closed"


def test_manual_actions(api):
    while date.fromisoformat(_last_session()).weekday() != 4:   # signal on a Friday so the next session is after Saturday
        add_session()
    plan = make_plan("CCC", atr=10.0)
    sig = _last_session()
    cid = tracker.create_call(plan, sig)
    qty0, px = plan["position"]["qty"], plan["signal_close"]
    act = lambda **kw: api.post(f"/api/calls/{cid}/action", json=kw)  # noqa: E731

    assert act(action="sell", price=px).status_code == 400            # not open yet
    r = act(action="buy")                                              # no price -> must not fill at Rs 0
    assert r.status_code == 400 and "price" in r.json()["detail"]
    assert act(action="buy", price=px, qty=-5).status_code == 400
    assert _call(cid)["status"] == "planned"

    # bought on a Saturday (no session that day)
    sat = date.fromisoformat(sig) + timedelta(days=1)
    while sat.weekday() != 5:
        sat += timedelta(days=1)
    r = act(action="buy", price=px, date=sat.isoformat())
    assert r.status_code == 200
    c = r.json()
    assert (c["status"], c["qty"], c["qty_open"], c["entry_price"], c["entry_date"]) == ("open", qty0, qty0, px, sat.isoformat())
    assert act(action="buy", price=px).status_code == 400              # already bought
    assert act(action="cancel").status_code == 400                      # cannot cancel an open position

    # averaging is refused until the latest daily check says the conditions are met
    p2 = round(px * 0.97, 2)
    assert api.get(f"/api/calls/{cid}").json()["average_ok"] is False
    r = act(action="average", price=p2, qty=100, date=sat.isoformat())
    assert r.status_code == 400 and "conditions are not met" in r.json()["detail"]
    _set_notes(cid, {"date": sat.isoformat(), "cause": "stock-specific (stock -6%)", "average_ok": False})
    r = act(action="average", price=p2, qty=100, date=sat.isoformat())
    assert r.status_code == 400 and "stock-specific" in r.json()["detail"]
    _set_notes(cid, {"date": "2000-01-03", "cause": "market-wide", "average_ok": True})      # stale check
    assert act(action="average", price=p2, qty=100, date=sat.isoformat()).status_code == 400
    _set_notes(cid, {"date": sat.isoformat(), "cause": "market-wide", "average_ok": True})
    assert api.get(f"/api/calls/{cid}").json()["average_ok"] is True

    # average once (capped at 10% of capital), never twice
    want = min(100, qty0)
    cap = config.MAX_POSITION_PCT * plan["position"]["capital"]
    if (qty0 + want) * p2 > cap:
        want = int(cap / p2) - qty0
    assert want > 0
    r = act(action="average", price=p2, qty=100, date=sat.isoformat())
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["averaged"] == 1 and c["qty"] == qty0 + want and c["qty_open"] == qty0 + want
    assert c["entry_price"] == round((qty0 * px + want * p2) / (qty0 + want), 2)
    assert c["qty_open"] * p2 <= cap
    r = act(action="average", price=p2, qty=1)
    assert r.status_code == 400 and "already averaged" in r.json()["detail"]

    # the next session must only process bars after the (non-session) manual entry date
    d = add_session()
    tracker.update_all(red_flag_check=False)
    c = _call(cid)
    assert c["status"] == "open" and c["last_date"] == d and c["qty_open"] == qty0 + want
    assert _event_kinds(cid) == ["plan", "fill", "average"]

    # partial then full manual exit
    total = c["qty"]
    r = act(action="sell", price=px + 5, qty=50, date=d)
    assert r.status_code == 200 and r.json()["qty_open"] == total - 50 and r.json()["status"] == "open"
    row = {x["id"]: x for x in api.get("/api/calls", params={"status": "open"}).json()}[cid]
    entry = row["entry_price"]
    assert row["unrealized"] == round((row["last_price"] - entry) * row["qty_open"] + row["realized"]
                                      - entry * (row["qty"] - row["qty_open"]) - row["charges"], 2)
    r = act(action="sell", price=px + 6, date=d)
    c = r.json()
    assert (c["status"], c["qty_open"], c["exit_reason"], c["exit_date"]) == ("closed", 0, "Manual exit", d)
    assert c["realized"] == pytest.approx(50 * (px + 5) + (total - 50) * (px + 6))
    assert act(action="sell", price=px).status_code == 400              # already closed
    assert act(action="bogus", price=1).status_code == 400
    assert api.post("/api/calls/999999/action", json={"action": "sell", "price": 1}).status_code == 404
    assert api.get("/api/calls/999999").status_code == 404
    assert _event_kinds(cid) == ["plan", "fill", "average", "exit", "exit"]

    # a planned call can be cancelled, and then nothing else
    pid = tracker.create_call(make_plan("CCC", atr=10.0), _last_session())
    assert api.post(f"/api/calls/{pid}/action", json={"action": "cancel"}).status_code == 400   # a reason is required
    c = api.post(f"/api/calls/{pid}/action", json={"action": "cancel", "reason": "  Price ran away  "}).json()
    assert (c["status"], c["skip_reason"], c["exit_reason"]) == ("cancelled", "Price ran away", "skipped by you")
    assert "Reason: Price ran away" in store.q1("SELECT message FROM call_events WHERE call_id=? AND kind='cancel'", (pid,))["message"]
    assert api.post(f"/api/calls/{pid}/action", json={"action": "buy", "price": px}).status_code == 400


def _steps(cid: int) -> list[str]:
    return [s["title"] for s in {p["id"]: p for p in tracker.positions()}[cid]["steps"]]


def _alerts(cid: int, prefix: str) -> int:
    return sum(e["message"].startswith(prefix) for e in
               store.q("SELECT message FROM call_events WHERE call_id=? AND kind='alert'", (cid,)))


def test_live_trade_books_targets_and_trails(api):
    plan = make_plan("AAA", atr=2.0)
    cid = tracker.create_call(plan, _last_session())
    act = lambda **kw: api.post(f"/api/calls/{cid}/action", json=kw)  # noqa: E731
    entry, t1, t2, qty = plan["signal_close"], plan["target1"], plan["target2"], plan["position"]["qty"]
    part = max(1, int(round(qty * config.T1_BOOK_FRACTION)))
    assert act(action="live").status_code == 200
    assert act(action="buy", price=entry, date=_last_session()).status_code == 200

    # Target 1 touched twice: one alert, nothing sold for you, a to-do to book it
    for _ in range(2):
        d = add_session({"AAA": (entry + 0.5, t1 + 0.5, entry, t1 - 1)})
        tracker.update_all(red_flag_check=False)
    c = _call(cid)
    assert (c["qty_open"], c["t1_done"]) == (qty, 0) and _alerts(cid, "Target 1") == 1
    assert "Target reached: book profit" in _steps(cid)

    # logging the sale at Target 1 books it: stop to the buy price, to-do to move the broker stop
    c = act(action="sell", price=t1, qty=part, date=d).json()
    assert (c["t1_done"], c["qty_open"], c["stop"]) == (1, qty - part, entry)
    assert _event_kinds(cid)[-1] == "target"
    steps = _steps(cid)
    assert any(s.startswith("Raise your stop-loss to") for s in steps) and "Target reached: book profit" not in steps

    # a run past Target 2: the trailing stop rises above the buy price, one Target 2 alert
    for k in range(2):
        hi = t2 + 4 + k
        add_session({"AAA": (t2, hi, t2 - 1, hi - 0.5)})
        tracker.update_all(red_flag_check=False)
    c = _call(cid)
    assert c["status"] == "open" and c["stop"] > entry and "trail" in _event_kinds(cid)
    assert _alerts(cid, "Target 2") == 1 and _alerts(cid, "Target 1") == 1

    # logging the Target 2 sale books it; selling the rest closes the trade
    c = act(action="sell", price=t2, qty=part, date=_last_session()).json()
    assert json.loads(c["plan"])["_t2_done"] is True and c["qty_open"] == qty - 2 * part
    assert "Target reached: book profit" not in _steps(cid)
    assert act(action="sell", price=t2 + 3, date=_last_session()).json()["status"] == "closed"


def test_live_check_endpoints_and_chat(api, monkeypatch):
    from tt import live
    monkeypatch.setattr(live, "market_state", lambda now=None: "open")
    plan = make_plan("BBB", atr=5.0)
    cid = tracker.create_call(plan, _last_session())
    lo, hi = plan["buy_zone"]
    try:
        d = api.get("/api/live/BBB", params={"price": hi - 1}).json()
        assert d["action"] == "BUY" and d["call_id"] == cid and d["price_source"] == "typed" and d["qty"] > 0
        assert api.get("/api/live/bbb", params={"price": hi + 1}).json()["action"] == "WAIT"
        assert api.get("/api/live/BBB", params={"price": plan["stop"] - 1}).json()["action"] == "SKIP"
        assert api.get("/api/live/BBB", params={"price": 0}).status_code == 400
        # no network in tests: the live quote is refused, so the user is asked to type the price
        d = api.get("/api/live/BBB").json()
        assert d["action"] == "NOPRICE" and "Type the price" in d["detail"]
        assert api.get("/api/live/ZZZZ", params={"price": 10}).json()["action"] == "NONE"
        res = api.get("/api/live").json()
        assert res["market"] == "open" and "BBB" not in [x["symbol"] for x in res["items"]]   # not bought: not listed
        out = _chat(api, f"BBB {hi - 1}")["text"]
        assert out.startswith("Buy ") and "price you typed" in out
        # market closed and no live quote: plan the next open from the last close
        monkeypatch.setattr(live, "market_state", lambda now=None: "closed")
        d = api.get("/api/live/BBB").json()
        assert d["action"] == "PLAN" and d["price_source"] == "close" and "at the open" in d["title"]
    finally:
        tracker.manual(cid, "cancel", None, reason="test cleanup")


def test_cause_analysis_red_flag_and_average_chat(api, monkeypatch):
    plan = make_plan("DDD", atr=5.0)
    cid = tracker.create_call(plan, _last_session())
    cl, stop = plan["signal_close"], plan["stop"]
    add_session({"DDD": (cl, cl + 1, cl - 1, cl)})
    tracker.update_all(red_flag_check=False)
    assert _call(cid)["status"] == "open"
    down = round(cl * 0.94, 2)                       # -6%, still above the stop
    assert down - 0.5 > stop
    d = add_session({"DDD": (cl - 2, cl - 1.5, down - 0.5, down)})
    tracker.update_all(red_flag_check=False)
    c = _call(cid)
    assert c["status"] == "open" and _event_kinds(cid) == ["plan", "fill", "cause"]
    msg = store.q1("SELECT message FROM call_events WHERE call_id=? AND kind='cause'", (cid,))["message"]
    assert "stock-specific" in msg and "do not average" in msg
    rows = {r["id"]: r for r in tracker.to_average()}
    assert rows[cid]["average_ok"] is False and rows[cid]["date"] == d
    assert cid in {r["id"] for r in api.get("/api/watchlist").json()["to_average"]}
    assert f"#{cid} DDD: stock-specific" in _chat(api, "average")["text"]
    assert f"#{cid} DDD open" in _chat(api, "holdings")["text"]

    # red-flag NSE filing on an open position -> one 'redflag' event, not duplicated on re-run
    flag = Fact(key="ann:42", label="Resignation of statutory auditor", value="auditor resigned",
                url="https://nsearchives.nseindia.com/corporate/x.pdf", as_of=d, fetched_at=FROZEN_NOW.isoformat(),
                tier=1, extra={"red_flags": ["Auditor resignation"], "positives": []}).finalize()
    monkeypatch.setattr(news, "announcements", lambda symbol, today, days=90: [flag] if symbol == "DDD" else [])
    tracker.update_all(red_flag_check=True)
    tracker.update_all(red_flag_check=True)
    assert _event_kinds(cid).count("redflag") == 1

    # chat logs manual actions on the call
    out = _chat(api, f"sold {cid} at {down}")["text"]
    assert out.startswith(f"Logged sell on call #{cid} DDD: status closed, qty open 0")


def test_pdf_generation_and_download(offline, api):
    plan = make_plan("AAA", atr=2.0)
    fname = pdfmod.plan_pdf(plan, offline["scan"])
    path = config.REPORTS_DIR / fname
    assert path.exists() and path.resolve().parent == Path(config.REPORTS_DIR).resolve()
    assert str(path.resolve()).startswith(str(_DATA))
    assert path.read_bytes()[:4] == b"%PDF"
    r = api.get(f"/api/pdf/{fname}")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content == path.read_bytes()
    assert api.get("/api/pdf/does_not_exist.pdf").status_code == 404
    assert api.get("/api/pdf/..%5Ctracker.db").status_code == 404        # no escaping the reports dir
    cid = store.q1("SELECT id FROM calls WHERE symbol='AAA' ORDER BY id LIMIT 1")["id"]
    r = api.post(f"/api/pdf/call/{cid}")
    assert r.status_code == 200 and (config.REPORTS_DIR / r.json()["pdf"]).exists()
    assert api.post("/api/pdf/call/999999").status_code == 404


# ---------------------------------------------------------------- catch-up of missed sessions
def _drop_scans_after(scan_id: int):
    with store.tx() as cx:
        cx.execute("DELETE FROM scans WHERE id > ?", (scan_id,))


def test_replayed_scan_sees_only_data_up_to_that_session(offline):
    first = store.q1("SELECT MAX(id) n FROM scans")["n"]
    try:
        before = _sessions_ending(END, 2)[0].isoformat()
        sc = signals.run_scan(create_call=False, as_of=before)
        assert sc["replayed"] is True and sc["regime"]["date"] == before
        assert (sc.get("pick") or {}).get("symbol") != "EEE"   # EEE broke out on END, one session later
        assert "Caught up" in sc["message"]
        again = signals.run_scan(create_call=False, as_of=END.isoformat())
        live = offline["scan"]["pick"]
        assert again["status"] == "pick" and again["pick"]["symbol"] == "EEE" and again["pick"]["replayed"] is True
        for k in ("buy_zone", "no_chase_above", "stop", "target1", "target2", "position"):
            assert again["pick"][k] == live[k], k   # a replay gives the same plan as the live scan did
    finally:
        _drop_scans_after(first)


def test_pipeline_catches_up_missed_sessions_in_order(monkeypatch):
    from tt import app as appmod, corp_actions, data_sync
    first = store.q1("SELECT MAX(id) n FROM scans")["n"]
    cid = None
    try:
        d1, d2, d3 = add_session(), add_session(), add_session()   # the app was off for these evenings
        monkeypatch.setattr(config, "TRACK_START", d1)
        assert signals.missed_sessions(d3) == [d1, d2]           # d3 is today's session: the normal scan
        now = datetime.fromisoformat(d3).replace(hour=19, tzinfo=config.IST)
        monkeypatch.setattr(store, "now_ist", lambda: now)
        monkeypatch.setattr(data_sync, "sync_range", lambda a, b, **k: {"ok": 0})
        monkeypatch.setattr(corp_actions, "sync_all", lambda **k: {})
        appmod.daily_pipeline()
        rows = store.q("SELECT data_date, status, result FROM scans WHERE id > ? ORDER BY id", (first,))
        assert [r["data_date"] for r in rows] == [d1, d2, d3]
        assert [bool(store.loads(r["result"]).get("replayed")) for r in rows] == [True, True, False]
        assert all(r["status"] in ("pick", "no_trade") for r in rows)
        assert signals.missed_sessions(d3) == []                 # a second run replays nothing

        # a hole before later scans is caught up too, without rewinding calls already walked past it
        with store.tx() as cx:
            cx.execute("DELETE FROM scans WHERE id > ? AND data_date = ?", (first, d1))
        assert signals.missed_sessions(d3) == [d1]
        cid = tracker.create_call(make_plan("AAA", atr=2.0), d2)
        tracker.update_all(red_flag_check=False)                 # walked to d3
        active = "SELECT id, last_date, status, qty_open FROM calls WHERE status IN ('open','planned') ORDER BY id"
        before = store.q(active)
        assert any(r["last_date"] == d3 for r in before), before   # something to protect
        tracker.update_all(red_flag_check=False, as_of=d1)
        assert store.q(active) == before
    finally:
        _drop_scans_after(first)
        with store.tx() as cx:   # leave no extra open call for later tests
            cx.execute("DELETE FROM call_events WHERE call_id IN (SELECT id FROM calls WHERE id = ?)", (cid,))
            cx.execute("DELETE FROM calls WHERE id = ?", (cid,))


def test_first_start_reports_progress_from_0_to_100(monkeypatch):
    from tt import app as appmod, corp_actions, data_sync
    seen = []

    def look():
        seen.append(dict(appmod.JOB["progress"]))

    def prices(a, b, progress=None, **k):
        for n in range(1, 5):
            progress(n, 4)
            look()
        return {"ok": 4}

    def actions(progress=None, **k):
        for n in range(1, 3):
            progress(n, 2)
            look()
        return {}

    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    monkeypatch.setattr(appmod, "JOB", {"log": [], "progress": None})
    monkeypatch.setattr(data_sync, "sync_range", prices)
    monkeypatch.setattr(data_sync, "sync_universe", lambda: 0)
    monkeypatch.setattr(corp_actions, "sync_all", actions)
    monkeypatch.setattr(signals, "missed_sessions", lambda upto: days)
    monkeypatch.setattr(tracker, "update_all", lambda **k: look() or {})
    monkeypatch.setattr(signals, "run_scan", lambda **k: look() or {"status": "no_trade", "message": "x"})
    last_sync = store.kv_get("last_sync")
    try:
        appmod.bootstrap_job()
    finally:
        store.kv_set("last_sync", last_sync)
    pct = [x["pct"] for x in seen]
    assert pct == sorted(pct) and 0 < pct[0] < 25          # only ever moves forward
    assert seen[0]["stage"] == "Downloading NSE price history" and seen[0]["detail"] == "1 of 4 files"
    replay = [x for x in seen if "Rebuilding" in x["stage"]]
    assert replay[0]["pct"] < replay[-1]["pct"] < 92 and replay[-1]["detail"] == "2 of 3 trading days"
    assert appmod.JOB["progress"]["pct"] == 100


def test_add_my_own_trade(api):
    """A stock bought at the broker that the app never picked (or picked before a restart lost it)."""
    days = [r["date"] for r in store.q("SELECT DISTINCT date FROM prices ORDER BY date DESC LIMIT 4")]
    now = datetime.fromisoformat(_last_session()).replace(hour=19, tzinfo=config.IST)
    before = {r["id"] for r in store.q("SELECT id FROM calls")}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(store, "now_ist", lambda: now)
        post = lambda **k: api.post("/api/calls", json={"symbol": "DDD", "price": 1, "qty": 5, **k})  # noqa: E731
        assert post(symbol="NOSUCH").status_code == 404 and post(symbol=" ").status_code == 404
        assert post(price=0).status_code == 400 and post(qty=0).status_code == 400
        assert "future" in post(date="2099-01-01").json()["detail"] and post(date="1 Jan").status_code == 400
        assert "Not enough NSE price history" in post(date="2001-01-01").json()["detail"]
        assert {r["id"] for r in store.q("SELECT id FROM calls")} == before          # a refused entry leaves nothing
        caps = signals.portfolio_caps("2099-01-01", pd.Series(dtype=str))["open_or_planned"]

        close = store.q1("SELECT close FROM prices WHERE symbol='DDD' AND date=?", (days[3],))["close"]
        r = api.post("/api/calls", json={"symbol": "ddd", "price": close, "qty": 9, "date": days[2]})
        assert r.status_code == 200, r.text
        c = r.json()
        plan = json.loads(c["plan"])
        assert (c["status"], c["mode"], c["origin"], c["qty"], c["entry_date"]) == ("open", "live", "own", 9, days[2])
        assert plan["data_date"] == days[3] and plan["signal_close"] == close   # levels as of the evening before the purchase
        assert c["stop"] == plan["stop"] < close < plan["target1"] < plan["target2"]
        assert plan["position"]["qty"] == 9 and "You added this trade" in plan["stop_reason"]
        assert signals.portfolio_caps("2099-01-01", pd.Series(dtype=str))["open_or_planned"] == caps   # uses no place
        assert "already" in api.post("/api/calls", json={"symbol": "DDD", "price": close, "qty": 9}).json()["detail"]

        tracker.update_all(red_flag_check=False, only=c["id"])                  # catches up from the buy date
        assert _call(c["id"])["last_date"] == days[0]
        pos = next(x for x in api.get("/api/home").json()["positions"] if x["id"] == c["id"])
        assert pos["origin"] == "own" and pos["steps"] and pos["sessions_held"] == 3
        d = add_session({"DDD": (close, close, plan["stop"] - 2, plan["stop"] - 1)})
        tracker.update_all(red_flag_check=False)
        assert _call(c["id"])["status"] == "open" and "alert" in _event_kinds(c["id"])   # real money: it tells, you sell
        assert d == _last_session()
        other = next(iter(before))
        assert api.delete(f"/api/calls/{other}").status_code == 400               # the app's own picks stay on record
        assert api.delete(f"/api/calls/{c['id']}").json() == {"ok": True}
        assert api.get(f"/api/calls/{c['id']}").status_code == 404 and not _event_kinds(c["id"])
        assert api.delete(f"/api/calls/{c['id']}").status_code == 404

        # bought far above the last close: the levels are measured from the price paid, never a stop above it
        far = tracker.add_own("DDD", round(close * 2, 2), 1)
        assert far["stop"] < close * 2 < json.loads(far["plan"])["target1"] and "your buy price" in json.loads(far["plan"])["stop_reason"]
        tracker.remove_own(far["id"])


def test_rescan_does_not_bring_back_a_skipped_pick(api):
    sig = "2026-10-30"
    cid = tracker.create_call(make_plan("DDD", atr=3.0), sig)
    assert not tracker.already_decided("DDD", sig)
    tracker.manual(cid, "cancel", None, reason="No money free")
    assert tracker.already_decided("DDD", sig) and not tracker.already_decided("DDD", "2026-10-29")


def test_half_saved_day_is_rolled_back():
    with pytest.raises(RuntimeError):
        with store.tx():
            store.kv_set("half", 1)      # a transaction inside another one
            raise RuntimeError("stopped here")
    assert store.kv_get("half") is None


# ---------------------------------------------------------------- shares you already hold (tt/holdings.py)
def _hold(sym):
    return store.q1("SELECT * FROM calls WHERE symbol=? AND origin='holding' ORDER BY id DESC LIMIT 1", (sym,))


def test_holdings_list_is_checked_before_anything_is_saved(api):
    before = store.q1("SELECT COUNT(*) n FROM calls")["n"]
    for text, why in (("", "at least one"), ("DDD 5", "Line 1"), ("CCC 5 300\nDDD x 10", "Line 2"), ("DDD 1.5 10", "whole number"),
                      ("DDD 5 0", "more than 0"), ("DDD 5 nan", "more than 0"), ("DDD 5 10\nddd 5 10", "already on line 1"), ("DDD 5 10 soon", "buy date"),
                      ("CCC 5 300\nNOSUCH 5 10", "NOSUCH"), ("CCC 5 300\nDDD 5 10 2099-01-01", "future")):
        r = api.post("/api/holdings", json={"text": text})
        assert r.status_code == 400 and why in r.json()["detail"], (text, r.text)
    assert store.q1("SELECT COUNT(*) n FROM calls")["n"] == before
    rows = holdings.parse('"TCS",1250,20.05\nABC 1,250 ₹2,408.50\nX 5 10 2026-12-28\nY 5 10 9.5')
    assert [(r["symbol"], r["qty"], r["price"], r["date"], r["last"]) for r in rows] == [
        ("TCS", 1250, 20.05, None, None), ("ABC", 1250, 2408.5, None, None), ("X", 5, 10, "2026-12-28", None), ("Y", 5, 10, None, 9.5)]


def test_holding_below_its_buy_price(api):
    """Bought at 3x today's price: levels come from today's close, and it stays out of the app's own record."""
    close = store.q1("SELECT close FROM prices WHERE symbol='CCC' ORDER BY date DESC LIMIT 1")["close"]
    tracker.update_all(red_flag_check=False)
    dash, summ = api.get("/api/dashboard").json(), api.get("/api/summary").json()
    caps = signals.portfolio_caps("2099-01-01", pd.Series(dtype=str))["open_or_planned"]
    r = api.post("/api/holdings", json={"text": f"CCC 9 {close * 3}\nBSEONLY 10 60.5 55.25"})
    assert r.status_code == 200 and [x["status"] for x in r.json()["items"]] == ["added", "added"], r.text
    try:
        c, plan = _hold("CCC"), json.loads(_hold("CCC")["plan"])
        assert c["stop"] < close < plan["target1"] < plan["target2"] < c["entry_price"] and plan["signal_close"] == close
        tracker.update_all(red_flag_check=False)
        home = api.get("/api/home").json()
        assert not {"CCC", "BSEONLY"} & {p["symbol"] for p in home["positions"] if p["origin"] == "holding"}
        h = {p["symbol"]: p for p in home["holdings"]}
        assert h["CCC"]["check"]["verdict"] in ("HOLD", "WATCH", "WEAK", "ADD") and h["CCC"]["check"]["add"] and h["CCC"]["steps"]
        assert h["BSEONLY"]["no_data"] and h["BSEONLY"]["stop"] is None and h["BSEONLY"]["last_price"] == 55.25
        assert api.get("/api/summary").json() == summ
        after = api.get("/api/dashboard").json()
        assert {k: v for k, v in after.items() if k != "holdings"} == {k: v for k, v in dash.items() if k != "holdings"}
        assert signals.portfolio_caps("2099-01-01", pd.Series(dtype=str))["open_or_planned"] == caps
        assert live.check("BSEONLY")["action"] == "NONE" and live.check("CCC")["call_id"] == c["id"]
        listed = [x["symbol"] for x in live.check_all()["items"]]          # real money only, and only what has levels
        real = {r["symbol"] for r in store.q("SELECT symbol FROM calls WHERE status='open' AND mode='live'")} - {"BSEONLY"}
        assert "CCC" in listed and len(listed) == len(set(listed)) and set(listed) == real
        assert api.get(f"/api/calls/{c['id']}").status_code == api.get(f"/api/calls/{_hold('BSEONLY')['id']}").status_code == 200
        if not h["CCC"]["check"]["average_ok"]:
            bad = api.post(f"/api/calls/{c['id']}/action", json={"action": "average", "price": close, "qty": 1})
            assert bad.status_code == 400 and bad.json()["detail"] == h["CCC"]["check"]["add"]

        # the list again: nothing twice; new numbers replace the old ones
        again = lambda t: [x["status"] for x in api.post("/api/holdings", json={"text": t}).json()["items"]]  # noqa: E731
        assert again(f"CCC 9 {close * 3}\nBSEONLY 10 60.5 55.25") == ["unchanged", "unchanged"]
        assert again(f"CCC 12 {close * 2}\nBSEONLY 10 60.5 80") == ["updated", "updated"]
        assert (_hold("CCC")["qty_open"], _hold("CCC")["entry_price"]) == (12, close * 2) and _hold("BSEONLY")["last_price"] == 80

        # Target 1: a third is sold, and the stop goes to where the levels started, not to the far higher buy price
        add_session({"CCC": (close, plan["target1"] + 1, close, plan["target1"])})
        tracker.update_all(red_flag_check=False)
        p = next(x for x in api.get("/api/home").json()["holdings"] if x["symbol"] == "CCC")
        assert p["steps"][0]["level"] == "act" and f"Rs {close:.2f}" in p["steps"][0]["detail"] and "buy price" not in p["steps"][0]["detail"]
        api.post(f"/api/calls/{c['id']}/action", json={"action": "sell", "price": plan["target1"], "qty": 4})
        assert _hold("CCC")["t1_done"] == 1 and close <= _hold("CCC")["stop"] < plan["target1"]
        # falls through the stop: it says sell, and does not sell by itself
        stop = _hold("CCC")["stop"]
        add_session({"CCC": (stop + 1, stop + 1, stop - 3, stop - 2)})
        tracker.update_all(red_flag_check=False)
        p = next(x for x in api.get("/api/home").json()["holdings"] if x["symbol"] == "CCC")
        assert "sell" in p["steps"][0]["title"].lower() and p["status"] == "open" and p["qty_open"] == 8
    finally:
        for s in ("CCC", "BSEONLY"):
            api.delete(f"/api/calls/{_hold(s)['id']}")
    assert not _hold("CCC") and not _hold("BSEONLY")


@pytest.mark.parametrize("close,s50,s200,hi,turn,verdict,word", [
    (100, 110, 120, 200, 50, "WEAK", "200-day average"), (130, 110, 120, 200, 50, "WATCH", "Not yet"),
    (130, 125, 120, 200, 50, "HOLD", "52-week high"), (130, 125, 120, 135, 50, "HOLD", "buy signal"),
    (130, 125, 120, 135, 2, "HOLD", "crore"), (20, 25, 30, 90, 50, "WEAK", "cheap"), (100, None, None, None, 50, "WATCH", "too short"),
    (6000, 5500, 5000, 6100, 50, "HOLD", "most for one stock")])
def test_holding_answers(monkeypatch, close, s50, s200, hi, turn, verdict, word):
    row = {"close": close, "atr": 3.0, "sma20": close, "sma50": s50, "sma200": s200, "hi252": hi, "med_turnover": turn}
    monkeypatch.setattr(signals, "_row", lambda p, s: row)
    monkeypatch.setattr(signals, "active_strategy", lambda: ("S3", {}))
    fired = []
    monkeypatch.setattr(strategies, "signals", lambda s, p: (pd.DataFrame({"X": [bool(fired)]}), None))
    panel = type("P", (), {"dates": pd.DatetimeIndex(["2026-10-30"])})
    call = {"qty": 10, "qty_open": 10, "averaged": 0}
    a = holdings.assess(panel, "X", call, {}, "ON")
    assert a["verdict"] == verdict and word in a["add"] and not a["average_ok"]
    fired.append(1)                                    # the app's buy signal on it: the one time it says buy more
    b = holdings.assess(panel, "X", call, {}, "ON")
    if verdict == "HOLD" and close == 130:
        assert b["verdict"] == "ADD" and b["average_ok"] and 0 < b["max_add"] <= 10
        assert holdings.assess(panel, "X", {**call, "averaged": 1}, {}, "ON")["verdict"] == "HOLD"     # once only
        assert holdings.assess(panel, "X", call, {}, "OFF")["verdict"] == "HOLD"                       # not in a falling market
    if close == 6000:
        assert b["verdict"] == "HOLD" and not b["average_ok"]                                          # already too big


def test_split_does_not_look_like_a_crash(api):
    close = store.q1("SELECT close FROM prices WHERE symbol='CCC' ORDER BY date DESC LIMIT 1")["close"]
    now = datetime.fromisoformat(_last_session()).replace(hour=19, tzinfo=config.IST)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(store, "now_ist", lambda: now)
        api.post("/api/holdings", json={"text": f"CCC 10 {close}"})
        old = _hold("CCC")
        d = add_session({"CCC": (close / 2, close / 2, close / 2, close / 2)})
        with store.tx() as c:
            c.execute("INSERT INTO corp_actions VALUES ('CCC',?,'Bonus 1:1',0.5,'u','x')", (d,))
        try:
            tracker.update_all(red_flag_check=False)
            tracker.update_all(red_flag_check=False)   # once only
            new = _hold("CCC")
            assert (new["qty_open"], new["qty"]) == (20, 20) and abs(new["entry_price"] - close / 2) < 0.01
            assert abs(new["stop"] - old["stop"] / 2) < 0.01 and "alert" not in _event_kinds(new["id"])
        finally:
            with store.tx() as c:
                c.execute("DELETE FROM corp_actions WHERE symbol='CCC' AND ex_date=?", (d,))
            api.delete(f"/api/calls/{old['id']}")


# ---------------------------------------------------------------- numbers behind the charts (tt/charts.py)
def test_chart_numbers_agree_with_the_app(api):
    """The value chart must end at the same worth and cost the holdings list shows, and a split must not bend it."""
    close = _last_close("CCC")
    api.post("/api/holdings", json={"text": f"CCC 9 {close * 2}\nBSEONLY 10 60.5 55.25"})
    now = datetime.fromisoformat(_last_session()).replace(hour=19, tzinfo=config.IST)
    try:
        v = api.get("/api/visuals").json()
        w, mine = v["worth"], store.q("SELECT symbol, qty_open, entry_price, last_price FROM calls WHERE status='open' AND mode='live' AND symbol!='BSEONLY'")
        assert "BSEONLY" in w["left_out"] and "CCC" not in w["left_out"]
        assert w["value"][-1] == pytest.approx(sum(r["qty_open"] * _last_close(r["symbol"]) for r in mine), abs=1)
        assert w["cost"] == pytest.approx(sum(r["qty_open"] * r["entry_price"] for r in mine), abs=0.1)
        assert len(w["dates"]) == len(w["value"]) and len(v["market"]["dates"]) == len(v["market"]["index"]) == len(v["market"]["average"])
        assert v["spark"]["close"]["CCC"][-1] == pytest.approx(close, abs=0.01)

        s = api.get("/api/series", params={"symbols": "ccc, NOSUCH", "days": 30}).json()
        assert list(s["close"]) == ["CCC"] and len(s["dates"]) == len(s["close"]["CCC"]) >= 30
        before = s["close"]["CCC"][-1]
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(store, "now_ist", lambda: now)
            d = add_session({"CCC": (close / 2, close / 2, close / 2, close / 2)})
            with store.tx() as c:
                c.execute("INSERT INTO corp_actions VALUES ('CCC',?,'Bonus 1:1',0.5,'u','x')", (d,))
            after = api.get("/api/series", params={"symbols": "CCC", "days": 30}).json()["close"]["CCC"]
            assert after[-2] == pytest.approx(before / 2, abs=0.02) and after[-1] == pytest.approx(close / 2, abs=0.02)
    finally:
        with store.tx() as c:
            c.execute("DELETE FROM corp_actions WHERE symbol='CCC'")
        for sym in ("CCC", "BSEONLY"):
            if _hold(sym):
                api.delete(f"/api/calls/{_hold(sym)['id']}")


def test_running_profit_ends_at_the_dashboard_number():
    """Bought 9, a third sold at Target 1, the rest still open: the chart's last point is the profit after charges."""
    from tt import charts
    days = [r["date"] for r in store.q("SELECT DISTINCT date FROM prices WHERE symbol='DDD' ORDER BY date DESC LIMIT 6")][::-1]
    px = {r["date"]: r["close"] for r in store.q("SELECT date, close FROM prices WHERE symbol='DDD'")}
    row = {"id": -1, "symbol": "DDD", "status": "open", "entry_date": days[1], "entry_price": 100.0, "qty_open": 6, "exit_date": None, "charges": 7.0}
    ev = [{"call_id": -1, "date": days[1], "kind": "fill", "price": 100.0, "qty": 9}, {"call_id": -1, "date": days[3], "kind": "target", "price": 120.0, "qty": 3}]
    p = charts.paper_pnl([row], ev)
    assert p["dates"] == days[1:]
    assert p["value"][0] == pytest.approx(9 * (px[days[1]] - 100) - 7, abs=1)
    assert p["value"][-1] == pytest.approx(3 * 20 + 6 * (px[days[-1]] - 100) - 7, abs=1)
    c = {"realized": 360.0, "entry_price": 100.0, "qty": 9, "qty_open": 6, "last_price": px[days[-1]], "charges": 7.0}
    assert p["value"][-1] == pytest.approx(tracker._open_pnl(c), abs=1)


def test_index_line_starts_level_with_the_strategy():
    from tt import charts
    d = json.loads((config.SEED_DIR / "index_history.json").read_text(encoding="utf8"))
    days = ["2021-01-04", "2022-01-03", "2023-12-29"]
    got = charts.benchmark(days, 1_000_000)
    assert got[0] == 1_000_000
    assert got[1:] == [pytest.approx(1_000_000 * d["close"][x] / d["close"][days[0]], abs=1) for x in days[1:]]
    assert charts.benchmark([], 1) == []
