"""Core calculation tests (run: python -m pytest -q)."""
import os
import tempfile
import time
from datetime import date

os.environ.setdefault("TT_DATA_DIR", tempfile.mkdtemp())

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import json  # noqa: E402
import pytest  # noqa: E402

from tt import analysis, chat, costs, news, tradeplan, verdict  # noqa: E402
from tt.confidence import Fact, tier_of, two_date_check  # noqa: E402
from tt.llm import verify_numbers  # noqa: E402
from tt.market import Panel, compute_indicators  # noqa: E402


def test_worked_charge_example():
    # Research note: Rs 1 lakh buy + Rs 1.05 lakh sell costs about Rs 243 at a zero-brokerage broker.
    total = costs.round_trip(100_000, 105_000)
    assert 240 <= total <= 246, total


def test_tax():
    assert costs.tax_on_gain(10_000, 100) == 2_000
    assert costs.tax_on_gain(-5_000, 100) == 0
    assert costs.tax_on_gain(200_000, 400, ltcg_exempt_left=125_000) == 75_000 * 0.125


def test_tiers_and_confidence():
    assert tier_of("https://nsearchives.nseindia.com/x.csv") == 1
    assert tier_of("https://www.business-standard.com/a") == 2
    assert tier_of("https://www.screener.in/company/TCS") == 3
    assert tier_of("https://t.me/tips") == 4
    f = Fact("k", "l", "v", "https://www.nseindia.com/api/x", "2026-11-20", "now", tier=1, date_check="pass").finalize()
    assert f.status == "fact" and f.score == 1.0
    g = Fact("k", "l", "v", "https://www.livemint.com/a", "2026-11-20", "now", tier=2).finalize()
    assert g.status == "unverified"
    g2 = Fact("k", "l", "v", "https://www.livemint.com/a", "2026-11-20", "now", tier=2, confirmations=1).finalize()
    assert g2.status == "fact"
    h = Fact("k", "l", "v", "https://www.nseindia.com/a", "2026-11-20", "now", tier=1, date_check="fail").finalize()
    assert h.status != "fact"
    z = Fact("k", "l", "v", "https://randomblog.example/a", "2026-11-20", "now").finalize()
    assert z.status == "discarded"


def test_two_date_check():
    assert two_date_check(date(2026, 11, 20), "2026-11-20") == "pass"
    assert two_date_check("2026-11-20", "2026-11-19") == "fail"
    assert two_date_check(None, "2026-11-19") == "n/a"


def test_expiry_last_tuesday_holiday_shift():
    assert tradeplan.last_tuesday(2026, 11) == date(2026, 11, 24)
    # 24 Nov 2026 is a holiday (Guru Nanak Jayanti) -> expiry moves to Monday 23 Nov
    assert tradeplan.next_monthly_expiry(date(2026, 11, 20), {date(2026, 11, 24)}) == date(2026, 11, 23)
    assert tradeplan.next_monthly_expiry(date(2026, 11, 25), set()) == date(2026, 12, 29)


def test_plan_levels_and_sizing():
    row = {"close": 1000.0, "atr": 20.0, "sma20": 980, "sma50": 950, "sma200": 900, "lo20": 960}
    p = tradeplan.build("X", "X Ltd", row, {"t1_days_median": 9.0}, 500_000, 1.0, "S2", "Breakout")
    assert p["stop"] == 950.0                      # 1000 - 2.5*20
    assert p["target1"] == 1075.0 and p["target2"] == 1150.0
    assert p["buy_zone"] == [995.0, 1005.0] and p["no_chase_above"] == 1020.0
    pos = p["position"]
    assert pos["max_loss"] <= 500_000 * 0.0075 + 1
    assert pos["value"] <= 500_000 * 0.10 + 1
    half = tradeplan.build("X", "X Ltd", row, {}, 500_000, 0.5, "S2", "Breakout")["position"]
    assert half["qty"] <= pos["qty"] // 2 + 1


def test_llm_number_guard():
    ctx = '{"close": 1234.5, "stop": 1180.25, "win_rate": 0.48}'
    assert verify_numbers("Stop is Rs 1,180.25 and close 1234.50", ctx) == []
    assert verify_numbers("Target is Rs 1999", ctx) == ["1999"]


def test_corporate_action_adjustment():
    """A 1:1 bonus (from NSE's corporate-actions feed) must not look like a 50% crash."""
    from tt import market, store
    from tt.corp_actions import parse_factor
    assert parse_factor("Bonus 1:1") == 0.5
    assert parse_factor("Bonus 4:1") == 0.2
    assert parse_factor("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share") == 0.2
    assert abs(parse_factor("Bonus 1:1/Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share") - 0.1) < 1e-9
    assert parse_factor("Dividend - Rs 13 Per Share") is None
    dates = pd.bdate_range("2024-01-01", periods=6)
    close = [100, 102, 104, 52, 53, 54]
    with store.tx() as c:
        c.execute("DELETE FROM prices WHERE symbol='ZZA'")
        c.executemany("INSERT INTO prices VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      [("ZZA", d.strftime("%Y-%m-%d"), "EQ", x, x, x, x, x, 1000, 10, 10, 500, 50) for d, x in zip(dates, close)])
        c.execute("INSERT OR REPLACE INTO universe VALUES ('ZZA','ZZA Ltd','X','INE0','u','t')")
        c.execute("INSERT OR REPLACE INTO corp_actions VALUES ('ZZA', ?, 'Bonus 1:1', 0.5, 'u', 't')",
                  (dates[3].strftime("%Y-%m-%d"),))
    p = market.load_panel(symbols=["ZZA"])
    adj = p.close["ZZA"].tolist()
    assert abs(adj[2] - 52) < 1e-6 and abs(adj[3] - 52) < 1e-6
    assert p.raw_close["ZZA"].iloc[0] == 100


def _synthetic_panel(n_days=700, n_sym=30, seed=1):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2021-01-01", periods=n_days)
    syms = [f"S{i}" for i in range(n_sym)]
    drift = rng.normal(0.0006, 0.0004, n_sym)
    rets = rng.normal(drift, 0.018, (n_days, n_sym))
    close = pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=dates, columns=syms)
    high, low = close * 1.01, close * 0.99
    open_ = close.shift(1).fillna(close) * (1 + rng.normal(0, 0.003, (n_days, n_sym)))
    vol = pd.DataFrame(rng.lognormal(12, 0.5, (n_days, n_sym)), index=dates, columns=syms)
    to = vol * close / 1e7
    dp = pd.DataFrame(rng.uniform(20, 70, (n_days, n_sym)), index=dates, columns=syms)
    ind = pd.Series({s: f"I{i % 5}" for i, s in enumerate(syms)})
    idx = pd.DataFrame({"Nifty 500": close.mean(axis=1) * 100}, index=dates)
    return Panel(open_, high, low, close, vol, to * 100, dp, close, ind, pd.Series({s: s for s in syms}), idx)


def test_backtest_runs_and_accounts():
    from tt import backtest
    from tt.strategies import BY_KEY
    p = _synthetic_panel()
    compute_indicators(p)
    for key in ("S1", "S2", "S3"):
        res = backtest.run(BY_KEY[key], p)
        m = backtest.metrics(res, p)
        eq = res["equity"]["equity"]
        assert (eq > 0).all()
        for t in res["trades"]:
            assert t["hold_days"] >= 0
            assert t["exit_date"] >= t["entry_date"]
        if m["trades"]:
            assert 0 <= m["win_rate"] <= 1
            assert m["max_drawdown"] <= 0


def test_stale_official_filing_is_background_not_decision():
    f = Fact("k", "l", "v", "https://www.nseindia.com/a", "2026-10-01", "now", tier=1, stale=True, date_check="pass").finalize()
    assert f.status == "background"


def test_price_cross_check():
    from types import SimpleNamespace
    from tt.signals import cross_check_price
    df = pd.DataFrame({"TckrSymb": ["AAA", "BBB"], "SctySrs": ["EQ", "EQ"], "ClsPric": [100.0, 200.0]})
    xc = SimpleNamespace(data=df, url="https://nsearchives.nseindia.com/content/cm/x.zip",
                         content_date=date(2026, 11, 23), label_date=date(2026, 11, 23))
    fact, err = cross_check_price(xc, "AAA", 100.2, "2026-11-23")
    assert err is None and fact["status"] == "fact"
    fact, err = cross_check_price(xc, "BBB", 190.0, "2026-11-23")
    assert err and fact["status"] != "fact"
    _, err = cross_check_price(xc, "ZZZ", 10.0, "2026-11-23")
    assert err
    _, err = cross_check_price(None, "AAA", 100.0, "2026-11-23")
    assert err


def test_password_gate(monkeypatch):
    import base64
    from fastapi.testclient import TestClient
    from tt import app as appmod, config
    monkeypatch.setattr(config, "APP_PASSWORD", "s3cret-test")
    c = TestClient(appmod.app)
    assert c.get("/api/summary").status_code == 401
    bad = base64.b64encode(b"x:wrong").decode()
    assert c.get("/api/summary", headers={"Authorization": f"Basic {bad}"}).status_code == 401
    good = base64.b64encode(b"anyone:s3cret-test").decode()
    assert c.get("/api/summary", headers={"Authorization": f"Basic {good}"}).status_code == 200
    monkeypatch.setattr(config, "APP_PASSWORD", "")
    assert c.get("/api/summary").status_code == 200


def _stub_analyse_market(monkeypatch):
    p = _synthetic_panel(n_days=700, n_sym=5, seed=4)
    compute_indicators(p)
    day = p.close.index[-1].date().isoformat()
    monkeypatch.setattr(analysis.signals, "ensure_fresh", lambda: {"latest": day, "fresh": True})
    monkeypatch.setattr(analysis, "load_panel", lambda **kwargs: p)
    monkeypatch.setattr(analysis.signals, "active_strategy", lambda: ("S2", None))
    return p.close.columns[0]


def test_slow_deep_check_blocks_within_budget(monkeypatch):
    sym = _stub_analyse_market(monkeypatch)
    budget = 1.0
    monkeypatch.setattr(analysis, "DEEP_CHECK_BUDGET_S", budget)

    def slow(symbol, company, today):
        time.sleep(budget + 2)
        return {"block_reasons": [], "warnings": [], "positives": [], "results": {},
                "shareholding": {}, "facts": [], "surveillance_urls": {}, "results_event": None}

    monkeypatch.setattr(news, "company_check", slow)
    started = time.perf_counter()
    a = analysis.analyse(sym, deep=True)
    assert time.perf_counter() - started < budget + 5
    assert any("not verified" in r for r in a["plan"]["blocked"])
    assert a["plan"]["surveillance_urls"]


def test_fast_deep_check_keeps_verdict(monkeypatch):
    sym = _stub_analyse_market(monkeypatch)

    def fast(symbol, company, today):
        return {"block_reasons": [], "warnings": ["Promoter pledge 6.0%"], "positives": [],
                "results": {}, "shareholding": {}, "facts": [], "surveillance_urls": {"asm": "test-url"},
                "results_event": None}

    monkeypatch.setattr(news, "company_check", fast)
    a = analysis.analyse(sym, deep=True)
    assert a["plan"]["blocked"] == []
    assert a["plan"]["company"]["warnings"] == ["Promoter pledge 6.0%"]
    assert not any("not verified" in r for r in a["plan"]["blocked"])


def test_unhandled_error_is_friendly():
    from fastapi.testclient import TestClient
    from tt import app as appmod

    def boom():
        raise RuntimeError("secret-internal-detail")

    appmod.app.add_api_route("/_boom", boom)
    route = appmod.app.routes.pop()
    mount_at = next(i for i, r in enumerate(appmod.app.routes) if getattr(r, "name", None) == "web")
    appmod.app.routes.insert(mount_at, route)
    try:
        c = TestClient(appmod.app, raise_server_exceptions=False)
        resp = c.get("/_boom")
        assert resp.status_code == 500
        detail = resp.json()["detail"]
        assert "ref " in detail and "secret-internal-detail" not in detail
    finally:
        appmod.app.routes.remove(route)


def test_chat_memory_error_is_friendly(monkeypatch):
    from fastapi.testclient import TestClient
    from tt import app as appmod

    def boom(*args, **kwargs):
        raise MemoryError("secret-internal-detail")

    monkeypatch.setattr(appmod.chat, "handle", boom)
    c = TestClient(appmod.app)
    text = c.post("/api/chat", json={"message": "hello"}).json()["text"]
    assert "ran out of memory" in text and "Traceback" not in text


def test_chat_hides_internal_exception_text(monkeypatch):
    from fastapi.testclient import TestClient
    from tt import app as appmod

    def boom(*args, **kwargs):
        raise ValueError("secret-internal-detail")

    monkeypatch.setattr(appmod.chat, "handle", boom)
    c = TestClient(appmod.app)
    text = c.post("/api/chat", json={"message": "hello"}).json()["text"]
    assert "secret-internal-detail" not in text and "ref " in text


@pytest.fixture
def dashboard_seed():
    from types import SimpleNamespace
    from tt import store

    calls, prices, logs = [], [], []

    def add_call(symbol, status, signal_date="2020-01-02", **kw):
        row = {"signal_date": signal_date, "symbol": symbol, "name": symbol, "strategy": "S2",
               "status": status, "mode": "paper", "plan": "{}", **kw}
        with store.tx() as c:
            cur = c.execute("INSERT INTO calls (%s) VALUES (%s)" % (",".join(row), ",".join("?" * len(row))),
                            tuple(row.values()))
            cid = cur.lastrowid
        calls.append(cid)
        return cid

    def add_event(cid, d, kind):
        with store.tx() as c:
            c.execute("INSERT INTO call_events (call_id,date,kind,message) VALUES (?,?,?,?)",
                      (cid, d, kind, "test"))

    def add_price(sym, d, close):
        with store.tx() as c:
            c.execute("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (sym, d, "EQ", close, close, close, close, close, 1000, 10, 10, 500, 50))
        prices.append((sym, d))

    def add_log(kind, d, fetched_at):
        with store.tx() as c:
            c.execute("INSERT OR REPLACE INTO sync_log VALUES (?,?,?,?,?,?,?,?,?)",
                      (kind, d, "https://nsearchives.nseindia.com/x.csv", d, d, fetched_at, "ok", 1, ""))
        logs.append((kind, d))

    yield SimpleNamespace(add_call=add_call, add_event=add_event, add_price=add_price, add_log=add_log)

    with store.tx() as c:
        if calls:
            ph = ",".join("?" * len(calls))
            c.execute(f"DELETE FROM call_events WHERE call_id IN ({ph})", tuple(calls))
            c.execute(f"DELETE FROM calls WHERE id IN ({ph})", tuple(calls))
        for sym, d in prices:
            c.execute("DELETE FROM prices WHERE symbol=? AND date=?", (sym, d))
        for kind, d in logs:
            c.execute("DELETE FROM sync_log WHERE kind=? AND date=?", (kind, d))


def _api_client():
    from fastapi.testclient import TestClient
    from tt import app as appmod
    return TestClient(appmod.app)


def test_dashboard_counts(dashboard_seed):
    s = dashboard_seed
    s.add_call("DAW", "closed", entry_date="2020-01-03", entry_price=100, qty=10, qty_open=0,
               realized=1100, charges=20, exit_reason="Manual exit")
    s.add_call("DAL", "closed", entry_date="2020-01-03", entry_price=200, qty=10, qty_open=0,
                         realized=1900, charges=20, exit_reason="Stop-loss (gap down)")
    s.add_call("DAE", "expired")
    opened = s.add_call("DAO", "open", entry_date="2020-01-03", entry_price=300, qty=5, qty_open=5, last_price=330)
    s.add_event(opened, "2020-01-04", "target")
    s.add_call("DAP", "planned")
    d = _api_client().get("/api/dashboard", params={"from": "2020-01-01", "to": "2020-01-10"}).json()
    assert (d["total_calls"], d["triggered"], d["not_triggered"], d["pending"], d["open"], d["closed"]) == (5, 3, 1, 1, 1, 2)
    assert (d["wins"], d["losses"], d["accuracy"], d["target_hits"], d["stop_hits"], d["other_closes"]) == (1, 1, 0.5, 1, 1, 1)
    assert d["range"] == {"from": "2020-01-01", "to": "2020-01-10"}
    assert (d["invested"], d["realized_pnl"], d["unrealized_pnl"], d["net_pnl"]) == (4500, -40, 150, 110)
    assert d["calls"] and d["calls"][0]["signal_date"] == "2020-01-02"


def test_dashboard_counts_profit_already_booked_on_an_open_trade(dashboard_seed):
    """A third sold at Target 1 is booked profit even while the rest is still held; charges come off the open part."""
    dashboard_seed.add_call("DBK", "open", entry_date="2020-01-03", entry_price=100, qty=9, qty_open=6, realized=360,
                            charges=10, last_price=110)
    d = _api_client().get("/api/dashboard", params={"from": "2020-01-01", "to": "2020-01-10"}).json()
    assert (d["realized_pnl"], d["unrealized_pnl"], d["net_pnl"]) == (60, 50, 110)
    assert d["calls"][0]["pnl"] == 110 and abs(d["calls"][0]["ret"] - 110 / 900) < 1e-3


def test_dashboard_date_filter_and_validation(dashboard_seed):
    s = dashboard_seed
    inside = s.add_call("DAIN", "planned", signal_date="2020-01-02")
    outside = s.add_call("DAOUT", "planned", signal_date="2020-01-20")
    c = _api_client()
    d = c.get("/api/dashboard", params={"from": "2020-01-01", "to": "2020-01-10"}).json()
    assert [r["id"] for r in d["calls"]] == [inside] and d["total_calls"] == 1
    assert outside not in {r["id"] for r in d["calls"]}
    bad = c.get("/api/dashboard", params={"from": "2020-02-30"})
    assert bad.status_code == 400 and "YYYY-MM-DD" in bad.json()["detail"]
    reversed_ = c.get("/api/dashboard", params={"from": "2020-01-10", "to": "2020-01-01"})
    assert reversed_.status_code == 400 and "after" in reversed_.json()["detail"]


def test_price_endpoint(dashboard_seed):
    s = dashboard_seed
    s.add_price("DXP", "2020-01-01", 100.0)
    s.add_price("DXP", "2020-01-02", 101.5)
    s.add_log("bhav", "2020-01-02", "2020-01-02T19:05:00+05:30")
    c = _api_client()
    assert c.get("/api/price/UNKNOWNXYZ").status_code == 404
    r = c.get("/api/price/DXP")
    assert r.status_code == 200
    assert r.json() == {"symbol": "DXP", "close": 101.5, "price_date": "2020-01-02",
                        "fetched_at": "2020-01-02T19:05:00+05:30"}


def test_dashboard_zero_closed_accuracy_is_null(dashboard_seed):
    dashboard_seed.add_call("DAP0", "planned", signal_date="2020-02-01")
    d = _api_client().get("/api/dashboard", params={"from": "2020-02-01", "to": "2020-02-02"}).json()
    assert d["closed"] == 0 and d["accuracy"] is None


def test_backtest_trades_endpoint_returns_active_strategy_list():
    from fastapi.testclient import TestClient
    from tt import app as appmod, store

    key = "TSTRA"
    trades = [{"symbol": "TCS", "entry_date": "2026-11-25", "exit_date": "2026-11-26", "entry": 1000.0,
               "avg_exit": 1020.0, "pnl": 200.0, "ret": 0.02, "r_mult": 1.0, "hold_days": 1,
               "t1_days": 1, "t2_days": None, "reason": "target"}]
    old = store.kv_get("active_strategy")
    with store.tx() as c:
        c.execute("INSERT INTO backtests (run_at,strategy,params,metrics,trades) VALUES (?,?,?,?,?)",
                  ("2026-11-26T10:00:00+05:30", key, "{}", "{}", store.dumps(trades)))
    store.kv_set("active_strategy", key)
    try:
        c = TestClient(appmod.app)
        r = c.get("/api/backtests").json()
        active = next(row for row in r["results"] if row["strategy"] == key)
        assert r["active"] == key and active["trades"] == trades and r["trades"] == trades
        assert c.get("/api/backtests/trades").json() == {"strategy": key, "trades": trades}
    finally:
        with store.tx() as c:
            c.execute("DELETE FROM backtests WHERE strategy=?", (key,))
            if old is None:
                c.execute("DELETE FROM kv WHERE key='active_strategy'")
        if old is not None:
            store.kv_set("active_strategy", old)


def _verdict_input():
    return {"symbol": "TCS", "name": "TCS", "data_date": "2026-11-26",
            "fetched_at": "2026-11-26T16:00:00+05:30", "passes_base": True, "signals_fired": [],
            "regime": {"state": "ON"},
            "plan": {"signal_close": 1005.0, "buy_zone": [990.0, 1010.0], "no_chase_above": 1020.0,
                     "stop": 950.0, "target1": 1075.0, "target2": 1150.0,
                     "t1_days_median": 16, "t2_days_median": 28, "blocked": [],
                     "indicators": {"sma20": 995.0, "sma50": 970.0, "sma200": 900.0, "hi252": 1030.0, "rsi2": 25.0},
                     "company": {"results": {}, "shareholding": {}, "warnings": [], "positives": []},
                     "company_facts": []}}


def test_verdict_avoid_on_hard_block():
    a = _verdict_input()
    a["plan"]["blocked"] = ["ASM surveillance from 2026-11-20"]
    v = verdict.verdict(a)
    assert v["verdict"] == "AVOID" and "ASM surveillance" in v["text"] and "2026-11-26" in v["reasons"][0]


def test_verdict_exit_on_stop_hit():
    a = _verdict_input()
    a["call"] = {"status": "open", "stop": 950.0, "last_price": 940.0}
    a["call_events"] = []
    v = verdict.verdict(a)
    assert v["verdict"] == "EXIT" and "940.00" in v["text"]


def test_verdict_exit_on_redflag_event():
    a = _verdict_input()
    a["call"] = {"status": "open", "stop": 950.0, "last_price": 1000.0}
    a["call_events"] = [{"kind": "redflag", "message": "Auditor resignation filed 2026-11-25"}]
    v = verdict.verdict(a)
    assert v["verdict"] == "EXIT" and "Auditor resignation" in v["text"]


def test_verdict_hold_on_open_call():
    a = _verdict_input()
    a["call"] = {"status": "open", "stop": 950.0, "last_price": 1000.0}
    v = verdict.verdict(a)
    assert v["verdict"] == "HOLD" and "not reached" in v["text"] and v["horizon"] == "short term"


def test_verdict_buy_on_signal():
    a = _verdict_input()
    a["signals_fired"] = ["S2"]
    v = verdict.verdict(a)
    assert v["verdict"] == "BUY" and "52-week-high breakout" in v["text"]
    assert "16 sessions to T1" in v["expected_duration"] and "28 to T2" in v["expected_duration"]


def test_verdict_wait_without_signal():
    v = verdict.verdict(_verdict_input())
    assert v["verdict"] == "WAIT" and "no strategy signal today" in v["text"]


def test_verdict_long_term_line():
    v = verdict.verdict(_verdict_input())
    assert v["long_term"] == "long term: trend intact, review quarterly"
    assert "long term: trend intact, review quarterly" in v["text"] and "short term:" in v["text"]
    a = _verdict_input()
    a["plan"]["company"]["warnings"] = ["Promoter pledge 6%"]
    assert verdict.verdict(a)["long_term"] == "long term: not a candidate"
    assert verdict.verdict(a)["text"].endswith(verdict.DISCLAIMER)


def test_bare_symbol_routes_to_verdict_without_llm(monkeypatch):
    a = _verdict_input()
    a["signals_fired"] = ["S2"]
    monkeypatch.setattr(analysis, "resolve_symbol", lambda text: "TCS")
    monkeypatch.setattr(analysis, "analyse", lambda sym: a)
    monkeypatch.setattr(chat.llm, "enabled", lambda: True)
    def forbidden(*args, **kwargs):
        raise AssertionError("LLM must not decide or write the verdict for a bare symbol")
    monkeypatch.setattr(chat.llm, "ask", forbidden)
    out = chat._route("TCS")
    assert out["verdict"]["verdict"] == "BUY" and out["text"].startswith("TCS (TCS) - BUY")
    assert "not investment advice" in out["text"]


def test_slash_alone_returns_help():
    assert chat._route("/")["text"] == chat.HELP
    assert "Things you can ask" in chat._route("/help")["text"]


def test_verdict_avoid_has_no_duration_and_large_amounts_in_crore():
    a = _verdict_input()
    a["plan"]["blocked"] = ["ASM surveillance from 2026-11-20"]
    v = verdict.verdict(a)
    assert "sessions" not in v["text"].split("\n")[0]
    assert "· no trade" in v["text"].split("\n")[0]
    assert verdict._crore(731_880_000_000) == "Rs 73,188.00 Cr"
    assert verdict._crore(12_500_000) == "Rs 1.25 Cr"
    assert verdict._crore(950) == "Rs 950.00"
    assert verdict._crore(None) == "data missing"


# ---------------------------------------------------------------- relative strength, quality gate, caps
def test_relative_strength_vs_index():
    p = _synthetic_panel()
    compute_indicators(p)
    ix = p.index["Nifty 500"]
    sym = "S0"
    k = 300
    want = (p.close[sym].iloc[k] / p.close[sym].iloc[k - 126] - 1) - (ix.iloc[k] / ix.iloc[k - 126] - 1)
    assert p.ind["rs126"][sym].iloc[k] == pytest.approx(want)
    assert p.ind["rs63"][sym].iloc[:63].isna().all()


def test_rs_filter_is_subset_of_s3():
    from tt.strategies import BY_KEY, signals
    p = _synthetic_panel()
    compute_indicators(p)
    s3, _ = signals(BY_KEY["S3"], p)
    s3r, _ = signals(BY_KEY["S3R"], p)
    assert not (s3r & ~s3).any().any()
    beats = (p.ind["rs63"] > 0) & (p.ind["rs126"] > 0)
    assert not (s3r & ~beats).any().any()


def test_rs_filter_passes_nothing_without_index_history():
    from tt.strategies import BY_KEY, signals
    p = _synthetic_panel()
    p.index = pd.DataFrame()
    compute_indicators(p)
    sig, _ = signals(BY_KEY["S3R"], p)
    assert not sig.any().any()


def test_quality_gate():
    def res(pat, yoy=None):
        r = {"quarter_end": "2026-09-30", "current": {"pat": pat}}
        if yoy is not None:
            r["pat_yoy"] = yoy
        return r
    block, warn = news.quality_gate(res(-5.0))
    assert block and "Loss-making" in block[0]
    block, warn = news.quality_gate(res(10.0, -0.40))
    assert block and "Profit down" in block[0]
    block, warn = news.quality_gate(res(10.0, -0.10))
    assert not block and warn
    assert news.quality_gate(res(10.0, 0.20)) == ([], [])
    block, warn = news.quality_gate({"error": "results API failed"})
    assert not block and "not checked" in warn[0]


def test_backtest_respects_monthly_entry_cap(monkeypatch):
    from tt import backtest
    from tt.strategies import BY_KEY
    monkeypatch.setattr(backtest, "MAX_NEW_ENTRIES_PER_MONTH", 1)
    p = _synthetic_panel(n_sym=40)
    compute_indicators(p)
    res = backtest.run(BY_KEY["S3"], p)
    months = pd.Series([t["entry_date"][:7] for t in res["trades"]])
    assert months.empty or months.value_counts().max() <= 1


def test_portfolio_caps(dashboard_seed, monkeypatch):
    from tt import signals
    industry = pd.Series({"CPA": "Banks", "CPB": "Banks", "CPC": "IT", "CPD": "IT"})
    d = "2030-05-20"
    dashboard_seed.add_call("CPA", "open", signal_date="2030-05-02", entry_date="2030-05-05")
    dashboard_seed.add_call("CPB", "planned", signal_date="2030-05-19")
    dashboard_seed.add_call("CPC", "closed", signal_date="2030-05-06", entry_date="2030-05-07")
    dashboard_seed.add_call("CPD", "planned", signal_date=d)          # today's own plan: not counted
    caps = signals.portfolio_caps(d, industry)
    assert caps["open_or_planned"] == 2 and caps["sector_counts"] == {"Banks": 2}
    assert caps["entries_this_month"] == 3 and caps["full_reason"] is None
    monkeypatch.setattr(signals, "MAX_NEW_ENTRIES_PER_MONTH", 3)
    assert "entries already this month" in signals.portfolio_caps(d, industry)["full_reason"]
    monkeypatch.setattr(signals, "MAX_OPEN_POSITIONS", 2)
    assert "already open or planned" in signals.portfolio_caps(d, industry)["full_reason"]


# ---------------------------------------------------------------- home screen
def _call_row(**kw):
    row = {"id": 1, "status": "open", "mode": "paper", "stop": 95.0, "last_date": "2030-01-10", "t1_done": 0}
    row.update(kw)
    return row


def test_next_steps_hold_and_trail():
    from tt import tracker
    plan = {"buy_zone": [99, 100], "no_chase_above": 102, "position": {"qty": 10}}
    steps = tracker.next_steps(_call_row(), plan, [], held=3)
    assert [s["level"] for s in steps] == ["wait"] and steps[0]["title"] == "Hold"
    ev = [{"date": "2030-01-10", "kind": "trail", "message": "Trailing stop raised to Rs 97.00"}]
    steps = tracker.next_steps(_call_row(stop=97.0), plan, ev, held=12)
    assert steps[0]["level"] == "act" and "97.00" in steps[0]["title"]
    old = [{"date": "2030-01-02", "kind": "trail", "message": "old"}]  # yesterday's event is not a to-do today
    assert tracker.next_steps(_call_row(), plan, old, held=12)[0]["title"] == "Hold"


def test_next_steps_planned_time_exit_and_red_flag():
    from tt import tracker
    plan = {"buy_zone": [99, 100], "no_chase_above": 102, "position": {"qty": 10}}
    s = tracker.next_steps(_call_row(status="planned"), plan, [], held=None)
    assert s[0]["level"] == "wait" and "102.00" in s[0]["detail"]
    s = tracker.next_steps(_call_row(status="planned", mode="live"), plan, [], held=None)
    assert s[0]["level"] == "act" and "Buy 10 shares" in s[0]["title"]
    s = tracker.next_steps(_call_row(), plan, [], held=45)
    assert s[0]["level"] == "act" and "time exit" in s[0]["title"]
    ev = [{"date": "2030-01-10", "kind": "redflag", "message": "RED FLAG"}]
    assert tracker.next_steps(_call_row(), plan, ev, held=5)[0]["title"] == "Exit this position"


def test_home_endpoint_shape(dashboard_seed):
    import json as _json
    plan = {"buy_zone": [99, 100], "no_chase_above": 102, "stop": 95, "target1": 107.5, "target2": 115,
            "position": {"qty": 10, "max_loss": 50}, "industry": "IT"}
    dashboard_seed.add_call("HOMEA", "open", signal_date="2030-01-02", entry_date="2030-01-03", entry_price=100.0,
                            qty=10, qty_open=10, last_price=104.0, last_date="2030-01-03", stop=95.0,
                            realized=0.0, charges=10.0, plan=_json.dumps(plan))
    r = _api_client().get("/api/home")
    assert r.status_code == 200
    d = r.json()
    for k in ("status", "regime", "positions", "summary", "strategy", "setups"):
        assert k in d
    p = next(x for x in d["positions"] if x["symbol"] == "HOMEA")
    assert p["pnl"] == pytest.approx(104.0 * 10 - 1000 - 10) and p["target1"] == 107.5 and p["steps"]


def test_plan_exit_text_matches_the_rules():
    from tt import tradeplan
    plan = tradeplan.build("X", "X Ltd", {"close": 100.0, "atr": 2.0, "sma20": 98.0, "sma50": 95.0, "sma200": 90.0,
                                          "lo20": 96.0}, {}, 500_000, 1.0, "S3", "Pullback")
    assert not any("50-DMA" in x for x in plan["if_up"]) and plan["if_up"][-2:] == tradeplan.EXIT_LINES
    old = {"if_up": ["Sell 33% at Target 1", "Sell another 33% at Target 2",
                     "Trail the rest: exit on a close below (highest close since entry - 3.0x ATR).",
                     "Exit fully on: trailing-stop close, a verified red-flag NSE filing, or close below the 50-DMA."]}
    assert tradeplan.fix_exit_text(old) and old["if_up"][:2] == ["Sell 33% at Target 1", "Sell another 33% at Target 2"]
    assert old["if_up"][2:] == tradeplan.EXIT_LINES and not tradeplan.fix_exit_text(old)


# ---------------------------------------------------------------- entry rules + live check
def test_backtest_entry_rules():
    from tt import backtest
    from tt.strategies import BY_KEY
    p = _synthetic_panel(n_sym=40)
    compute_indicators(p)
    s = BY_KEY["S3"]
    base = backtest.run(s, p)
    assert base["missed"] == 0
    deep = backtest.run(s, p, entry="limit", entry_k=-3.0)        # limit far below: few fills
    assert deep["missed"] > 0 and len(deep["trades"]) <= len(base["trades"])
    dip = backtest.run(s, p, entry="dip", entry_k=0.5)
    for res in (deep, dip):
        for t in res["trades"]:
            assert t["exit_date"] >= t["entry_date"]
        assert (res["equity"]["equity"] > 0).all()


def _live_plan(**kw):
    plan = {"symbol": "ABDL", "name": "Allied Blenders", "buy_zone": [814.0, 824.0], "no_chase_above": 840.0,
            "stop": 780.0, "target1": 890.0, "target2": 950.0, "signal_close": 819.0, "atr": 16.0,
            "position": {"capital": 500_000, "size_mult": 1.0, "qty": 85}}
    plan.update(kw)
    return plan


def _q(last, low=None, source="nse"):
    from tt import live
    return live.Quote(symbol="ABDL", last=last, low=low if low is not None else last, source=source,
                      as_of="2026-12-14T10:15:00")


def test_live_decide_planned():
    from tt import live
    plan = _live_plan()
    buy = live.decide(plan, _q(812.0))                     # the user's example: under the 824 limit
    assert buy["action"] == "BUY" and buy["qty"] > 0
    assert buy["qty"] == min(int(500_000 * 0.0075 // (812 - 780)), int(50_000 // 812))
    assert "Don't wait for a lower price" in buy["detail"]
    assert live.decide(plan, _q(830.0))["action"] == "WAIT"
    high = live.decide(plan, _q(845.0))
    assert high["action"] == "WAIT" and "don't chase" in high["title"]
    assert live.decide(plan, _q(779.0))["action"] == "SKIP"
    assert live.decide(plan, _q(800.0, low=779.0))["action"] == "SKIP"   # touched the stop earlier today
    pre = live.decide(plan, _q(830.0), state="pre-open")
    assert pre["action"] == "PLAN" and "at the open" in pre["title"]


def test_live_decide_open_position():
    from tt import live
    plan = _live_plan()
    call = {"id": 7, "status": "open", "stop": 780.0, "t1_done": 0, "qty": 90, "qty_open": 90, "entry_price": 820.0}
    assert live.decide(plan, _q(850.0), call)["action"] == "HOLD"
    assert live.decide(plan, _q(779.0), call)["action"] == "SELL"
    t1 = live.decide(plan, _q(891.0), call)
    assert t1["action"] == "BOOK" and "Target 1" in t1["title"] and "30 shares" in t1["title"]
    done = dict(call, t1_done=1, stop=820.0)
    assert live.decide(plan, _q(900.0), done)["action"] == "HOLD"
    assert live.decide(dict(plan, _t2_done=True), _q(960.0), done)["action"] == "HOLD"
    assert live.decide(plan, _q(951.0), done)["action"] == "BOOK"


def test_parse_nse_quote():
    from tt import live
    js = {"info": {"symbol": "ABDL"}, "metadata": {"lastUpdateTime": "14-Dec-2026 10:15:32"},
          "priceInfo": {"lastPrice": 812.5, "open": 826, "previousClose": 819.0, "pChange": -0.79,
                        "intraDayHighLow": {"min": 809.1, "max": 829.95, "value": 812.5}}}
    q = live.parse_nse_quote("ABDL", js, "https://www.nseindia.com/api/quote-equity?symbol=ABDL")
    assert (q.last, q.open, q.low, q.high, q.prev_close, q.source) == (812.5, 826.0, 809.1, 829.95, 819.0, "nse")
    assert q.as_of == "2026-12-14T10:15:32"
    with pytest.raises(live.LiveUnavailable):
        live.parse_nse_quote("ABDL", {"priceInfo": {}})


def test_live_market_state(monkeypatch):
    from datetime import datetime
    from tt import live, signals
    monkeypatch.setattr(signals, "holidays", lambda: {date(2026, 12, 25)})
    at = lambda *a: datetime(*a)  # noqa: E731
    assert live.market_state(at(2026, 12, 14, 10, 0)) == "open"
    assert live.market_state(at(2026, 12, 14, 9, 5)) == "pre-open"
    assert live.market_state(at(2026, 12, 14, 15, 30)) == "closed"
    assert live.market_state(at(2026, 12, 13, 11, 0)) == "closed"     # Sunday
    assert live.market_state(at(2026, 12, 25, 11, 0)) == "closed"     # holiday


def test_live_chat_routes(monkeypatch):
    from tt import live
    seen = []
    monkeypatch.setattr(analysis, "resolve_symbol", lambda text: text.upper())
    monkeypatch.setattr(live, "check", lambda sym, price=None: seen.append((sym, price)) or
                        {"symbol": sym, "action": "BUY", "title": "Buy", "detail": "d", "price": price})
    for msg, want in [("ABDL 812", ("ABDL", 812.0)), ("abdl at rs 812.5", ("ABDL", 812.5)),
                      ("ABDL now", ("ABDL", None)), ("buy ABDL?", ("ABDL", None)),
                      ("should i buy abdl at 812", ("ABDL", 812.0)), ("/ABDL ₹812", ("ABDL", 812.0))]:
        out = chat._route(msg)
        assert seen[-1] == want, msg
        assert "not investment advice" in out["text"]
    n = len(seen)
    assert chat._route("bought 999 at 1450")["text"].startswith("Not done")   # trade logging still wins
    assert len(seen) == n


def test_live_quote_pauses_after_a_refusal(monkeypatch):
    from tt import live, nse
    calls = []
    def refuse(url, retries=3, api=False):
        calls.append(retries)
        raise nse.requests.HTTPError("403 for quote")
    monkeypatch.setattr(nse.client, "get", refuse)
    monkeypatch.setattr(live, "LIVE_PROVIDER", "nse")
    monkeypatch.setattr(live, "_fail", {"until": 0.0, "why": ""})
    monkeypatch.setattr(live, "_cache", {})
    for _ in range(3):
        with pytest.raises(live.LiveUnavailable, match="403"):
            live.quote("ABDL")
    assert calls == [1]          # one attempt, no retries, then paused


# ---------------------------------------------------------------- pick explanation
def _explain_row(**kw):
    row = {"close": 820.0, "raw_close": 820.0, "open": 812.0, "atr": 16.0, "sma20": 812.0, "sma50": 790.0,
           "sma200": 700.0, "hi252": 880.0, "hi252_prev": 880.0, "rsi2": 6.5, "ret63": 0.12, "vol_ratio": 1.1,
           "med_turnover": 45.0, "rs63": 0.05, "rs126": 0.08, "deliv_ratio": 1.0, "sector_rank": 0.5, "mom_score": 1.2}
    row.update(kw)
    return row


def test_explain_pick_s3():
    from tt import explain
    from tt.strategies import BY_KEY
    regime = {"state": "PARTIAL", "breadth": 0.49}
    caps = {"open_or_planned": 3, "entries_this_month": 2, "sector_counts": {"Beverages": 1}}
    company = {"results": {"pat_yoy": 0.18, "current": {"pat": 1.2e9}}}
    ex = explain.build(BY_KEY["S3"], _explain_row(), "Allied Blenders", "Beverages", regime, caps, company,
                       {"trades": 291, "win_rate": 0.533, "expectancy": 0.029, "cagr_after_cost_tax": 0.075},
                       rank=2, n_signals=4, skipped=["XYZ (already held)"])
    assert ex["met"] == ex["total"] and ex["total"] >= 15
    rules = {c["rule"]: c for c in ex["conditions"]}
    assert rules["RSI(2) below 10 (a short, sharp dip)"]["value"] == "6.5"
    assert rules["Price within 1 ATR of the 20-day average (dip, not a breakdown)"]["value"].startswith("0.50 ATR")
    assert rules["Market regime allows new trades (Nifty 500 trend and breadth)"]["value"] == "PARTIAL, breadth 49%; size 50%"
    text = " ".join(ex["reasons"])
    assert "RSI(2) is 6" in text and "ranked #2 by momentum of the 4" in text and "XYZ (already held)" in text
    assert "53% of 291 trades" in text
    st = ex["strategy"]
    assert st["key"] == "S3" and "Pullback" in st["summary"] and any(h.startswith("Exit:") for h in st["how"])
    assert st["tested"]["trades"] == 291


def test_explain_shows_failed_and_unchecked_conditions():
    from tt import explain
    from tt.strategies import BY_KEY
    ex = explain.build(BY_KEY["S3"], _explain_row(rsi2=35.0, close=860.0), "X", "IT", {"state": "ON", "breadth": 0.6},
                       None, None, None)
    rules = {c["rule"]: c for c in ex["conditions"]}
    assert rules["RSI(2) below 10 (a short, sharp dip)"]["ok"] is False
    assert rules["Price within 1 ATR of the 20-day average (dip, not a breakdown)"]["ok"] is False
    assert [c["value"] for c in ex["conditions"] if c["group"] == "Company checks"] == ["not checked"]
    assert not any(c["group"] == "Market and portfolio" and "open trades" in c["rule"] for c in ex["conditions"])
    assert ex["met"] < ex["total"]
    blocked = explain.conditions(BY_KEY["S3"], _explain_row(), {"state": "ON", "breadth": 0.6}, None, "IT",
                                 {"results": {}}, ["Results board meeting on 2026-12-22 (within 3-day blackout)"])
    rows = {c["rule"]: c for c in blocked}
    assert rows["No results board meeting in the next 3 days"]["ok"] is False
    assert rows["Not under NSE surveillance (ASM/GSM) or an F&O ban, no red-flag filing"]["ok"] is True


def test_explain_in_chat_today(monkeypatch):
    from tt import explain, signals
    from tt.strategies import BY_KEY
    plan = tradeplan.build("ABDL", "Allied Blenders", _explain_row(), {}, 500_000, 1.0, "S3", "Pullback in uptrend")
    plan["data_date"] = "2026-12-18"
    plan["explain"] = explain.build(BY_KEY["S3"], _explain_row(), "Allied Blenders", "Beverages",
                                    {"state": "ON", "breadth": 0.6}, None, {"results": {}}, None)
    plan["why"] = plan["explain"]["reasons"]
    monkeypatch.setattr(signals, "latest_scan", lambda: {"status": "pick", "pick": plan})
    text = chat._route("today")["text"]
    assert "Strategy: Pullback in uptrend (S3)" in text and "Why this stock:" in text
    assert "Buy conditions (" in text and "[ok] RSI(2) below 10" in text


def test_stock_record_replays_one_stock():
    from tt import backtest
    from tt.strategies import BY_KEY
    p = _synthetic_panel(n_sym=40)
    compute_indicators(p)
    s = BY_KEY["S3"]
    pre = backtest.precompute(s, p)
    sig = pre[0]
    sym = sig.sum().idxmax()                       # the stock with the most buy signals
    rec = backtest.stock_record(s, p, sym, start=str(p.dates[0].date()), pre=pre)
    assert rec["symbol"] == sym and rec["trades"] == rec["wins"] + rec["losses"] > 0
    assert rec["trades"] <= int(sig[sym].sum())    # one position at a time: never more trades than signals
    alone = backtest.run(s, p, start=rec["since"], only=sym, pre=pre)["trades"]
    assert alone and {t["symbol"] for t in alone} == {sym}
    rets = [t["ret"] for t in alone]
    assert rec["avg_ret"] == pytest.approx(sum(rets) / len(rets), abs=1e-4)
    if rec["wins"]:
        assert rec["avg_gain"] > 0 and rec["best"] >= rec["avg_gain"]
    if rec["losses"]:
        assert rec["avg_loss"] <= 0 and rec["worst"] <= rec["avg_loss"]
    assert len(rec["recent"]) == min(5, rec["trades"])
    assert rec["recent"][0]["exit_date"] >= rec["recent"][-1]["exit_date"]   # newest first
    assert json.dumps(rec)                                                     # plain numbers only
    # a symbol that never signalled has an empty record
    quiet = sig.sum().idxmin()
    if not sig[quiet].any():
        assert backtest.stock_record(s, p, quiet, pre=pre)["trades"] == 0


def test_history_line_wording():
    from tt import explain
    h = {"since": "2021-01-01", "until": "2026-12-18", "trades": 8, "wins": 4, "losses": 4, "avg_gain": 0.165,
         "avg_loss": -0.094, "avg_ret": 0.035}
    line = explain.history_line(h, "MCX")
    assert line.startswith("Past record on MCX: since Jan 2021 this strategy bought it 8 times")
    assert "4 won (avg +16.5%)" in line and "4 lost (avg -9.4%)" in line and "+3.5% per trade" in line
    few = explain.history_line(dict(h, trades=2, wins=2, losses=0), "X")
    assert "lost" not in few and "hint, not proof" in few
    assert "no track record" in explain.history_line(dict(h, trades=0, wins=0, losses=0), "Y")
    assert explain.history_line(None, "Z") is None


def test_stock_history_prefers_the_longer_seed_record(monkeypatch):
    from tt import backtest, explain
    from tt.strategies import BY_KEY
    short = {"symbol": "MCX", "strategy": "S3", "since": "2025-09-01", "until": "2026-12-18", "trades": 1,
             "wins": 1, "losses": 0, "recent": []}
    seed = {"since": "2021-01-01", "until": "2026-12-15", "trades": 8, "wins": 4, "losses": 4, "recent": []}
    monkeypatch.setattr(backtest, "stock_record", lambda *a, **k: dict(short))
    monkeypatch.setattr(explain, "_SEED", {"S3": {"MCX": seed}})
    p = _synthetic_panel(n_sym=5)
    h = explain.stock_history(BY_KEY["S3"], p, "MCX", end="2026-12-18")
    assert h["source"] == "seed" and h["trades"] == 8
    # a replay of a session before the seed was exported must not see the seed's later trades
    h = explain.stock_history(BY_KEY["S3"], p, "MCX", end="2026-12-01")
    assert h["source"] == "replay" and h["trades"] == 1
