"""FastAPI web app + daily scheduler.  Run:  python -m tt.app   (http://localhost:8000)"""
from __future__ import annotations

import json
import os
import logging
import threading
import time
import traceback
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from uuid import uuid4

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import analysis, backup, charts, chat, cloud, holdings, data_sync, history, live, llm, pdf, signals, store, tracker, tradeplan
from .backtest import FIRST_TRADABLE
from .config import (DAILY_SCAN_HOUR_IST, DAILY_SCAN_MINUTE_IST, DEFAULT_CAPITAL, REPORTS_DIR, WEB_DIR)
from .strategies import BY_KEY, CATALOG

log = logging.getLogger("tt.app")


@asynccontextmanager
async def lifespan(app_: FastAPI):
    _start()
    yield
    cloud.stop()


app = FastAPI(title="Trade Tracker", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)      # the chart data and scripts shrink to about a quarter


def _friendly_error(exc: Exception, rid: str, chat: bool = False) -> str:
    if isinstance(exc, MemoryError):
        return "The server ran out of memory while processing this. Try again, or analyse a smaller set of stocks."
    if isinstance(exc, TimeoutError):
        return "The market data source took too long to respond. Please try again in a minute."
    if chat:
        return f"I could not complete that request (ref {rid}). Please try again. Details are in the server log."
    return (f"Something went wrong while processing your request (ref {rid}). Please try again in a minute. "
            "If it keeps happening, check the server log.")


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    rid = uuid4().hex[:8]
    log.exception("Unhandled error (ref %s) on %s %s", rid, request.method, request.url.path)
    return JSONResponse({"detail": _friendly_error(exc, rid)},
                        status_code=503 if isinstance(exc, TimeoutError) else 500)


@app.middleware("http")
async def save_entries(request, call_next):
    """With an outside database (tt/cloud.py): an entry made here is sent there before the page says it is saved."""
    from starlette.concurrency import run_in_threadpool
    path = request.url.path
    if (not cloud.enabled() or request.method not in ("POST", "DELETE") or not path.startswith("/api/")
            or path.startswith(("/api/run/", "/api/pdf/"))):
        return await call_next(request)
    if not cloud.ready():
        return JSONResponse({"detail": "Your saved trades are still loading, so this was not saved. "
                                       "Please try again in a minute."}, status_code=503)
    response = await call_next(request)
    if response.status_code < 400:
        try:
            await run_in_threadpool(cloud.save_now)
        except cloud.Conflict:
            return JSONResponse({"detail": "The app was restarting, so this was not saved. "
                                           "Please reload the page in a minute and enter it again."}, status_code=409)
        except Exception as e:   # kept here and sent again in the background; the status bar says so
            log.warning("entry not in the outside database yet: %s", e if isinstance(e, cloud.Unavailable) else type(e).__name__)
    return response


@app.middleware("http")
async def require_password(request, call_next):
    """HTTP Basic login on every route when TT_PASSWORD is set (needed before exposing the app publicly)."""
    import base64
    import secrets
    from fastapi.responses import Response
    from .config import APP_PASSWORD
    if not APP_PASSWORD or request.url.path == "/healthz":
        return await call_next(request)
    auth = request.headers.get("authorization", "")
    ok = False
    if auth.lower().startswith("basic "):
        try:
            _, _, pw = base64.b64decode(auth[6:]).decode("utf8").partition(":")
            ok = secrets.compare_digest(pw.encode(), APP_PASSWORD.encode())
        except Exception:
            ok = False
    if not ok:
        return Response("Login required", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Trade Tracker", charset="UTF-8"'})
    return await call_next(request)

# ---------------------------------------------------------------- background jobs
_job_lock = threading.Lock()
JOB: dict = {"name": None, "started": None, "finished": None, "ok": None, "log": [], "result": None, "progress": None}


def _run_job(name: str, fn):
    if not _job_lock.acquire(blocking=False):
        return False

    def wrap():
        JOB.update(name=name, started=store.now_ist().isoformat(), finished=None, ok=None, log=[], result=None, progress=None)
        try:
            JOB["result"] = fn()
            JOB["ok"] = True
        except Exception as e:  # surfaced in the UI
            JOB["ok"] = False
            JOB["log"].append(f"{type(e).__name__}: {e}")
            log.error(traceback.format_exc())
        finally:
            JOB["finished"] = store.now_ist().isoformat()
            _job_lock.release()
    threading.Thread(target=wrap, daemon=True).start()
    return True


def _step(msg):
    JOB["log"].append(f"{store.now_ist():%H:%M:%S} {msg}")
    log.info(msg)


def _stage(lo: float, hi: float, label: str, unit: str = "", begin: bool = True):
    """Start one stage of a data job, covering lo..hi percent of the progress bar. Returns tick(done, total).
    The shares are rough guesses at how long each stage takes on the free server. begin=False: show the stage
    only from its first tick."""
    def tick(done: int, total: int):
        pct = lo + (hi - lo) * (done / total if total else 1)
        before = (JOB.get("progress") or {}).get("pct", 0)
        JOB["progress"] = {"pct": round(max(before, min(pct, 100)), 1), "stage": label,   # never moves back
                           "detail": f"{done} of {total} {unit}" if unit and total else ""}
    if begin:
        tick(0, 1)
        JOB["progress"]["detail"] = ""
    return tick


def daily_pipeline(first_start: bool = False):
    """Sync, catch up missed sessions, update the trades, scan. `first_start`: the history was just loaded
    (35% of the bar), so this covers the rest."""
    cloud.ensure_ready()   # never build on a server that could not load your saved trades
    if cloud.restore_if_waiting():
        _step("Restored your backup")
    a, b, c = (35, 36, 37) if first_start else (0, 15, 25)
    _step("Checking NSE trading calendar and syncing latest files (two-date check)")
    tick = _stage(a, b, "Downloading the latest NSE prices", "files")
    exp = signals.expected_data_date()
    start = exp - timedelta(days=10)
    last = store.q1("SELECT MAX(data_date) d FROM scans WHERE status IN ('pick','no_trade')")["d"]
    if last and date.fromisoformat(last) < start:  # the app was off for a while: fetch the gap too
        start = max(date.fromisoformat(last) + timedelta(days=1), exp - timedelta(days=100))
    stats = data_sync.sync_range(start, exp, progress=tick)
    _step(f"Sync: {stats}")
    store.kv_set("last_sync", {"at": store.now_ist().isoformat(), "stats": stats})
    from . import corp_actions
    tick = _stage(b, c, "Checking splits and bonuses", "stocks")
    _step(f"Corporate actions (splits/bonuses, refreshed weekly): {corp_actions.sync_all(max_age_days=7, progress=tick)}")
    missed = signals.missed_sessions(exp.isoformat())
    if first_start and not missed and last == exp.isoformat():   # restarted after this session's scan was saved
        _step(f"Your saved trades and the scan for {last} are loaded; nothing new to do")
        _stage(100, 100, "Done")
        return {"status": "loaded", "message": f"Loaded the saved scan for {last}"}
    if missed:
        _step(f"Catching up {len(missed)} session(s) with no scan yet: {', '.join(missed)}")
        tick = _stage(c, 92, "Rebuilding your trade record, one day at a time", "trading days")
        for n, d in enumerate(missed):
            if cloud.restore_waiting():       # between two days nothing is half done: put it back, then start over
                return daily_pipeline(first_start)
            tick(n, len(missed))
            tracker.update_all(red_flag_check=False, as_of=d)
            r = signals.run_scan(as_of=d)
            _step(f"{d}: {r.get('message')}")
    _stage(92 if missed else 30, 95 if missed else 50, "Updating your trades")
    _step("Updating open and planned calls with the new session")
    t = tracker.update_all()
    _step(f"Tracker: {t}")
    _stage(95 if missed else 50, 99, "Looking for today's pick")
    _step("Running daily scan (regime, gates, ranking, company checks)")
    r = signals.run_scan()
    _step(r.get("message", r.get("status")))
    _stage(100, 100, "Done")
    return {"status": r.get("status"), "message": r.get("message")}


def backtest_job():
    from . import backtest
    from .market import compute_indicators, load_panel
    _step("Loading full NSE history panel")
    p = load_panel()
    if len(p.dates) < 750:
        raise RuntimeError(f"Only {len(p.dates)} sessions of history here; backtests need 3+ years. "
                           "Run backtests on the local copy (full history); this server shows those seeded results.")
    compute_indicators(p)
    _step(f"Panel {p.close.shape[0]} sessions x {p.close.shape[1]} stocks; running {len(CATALOG)} strategies")
    res = backtest.run_catalog(p)
    w = backtest.choose_winner(res)
    if w:
        store.kv_set("active_strategy", w["strategy"])
        _step(f"Winner: {w['strategy']} (positive in both periods, stable under +-20% parameters)")
    else:
        _step("No strategy passed every robustness test; keeping the current active strategy")
    store.kv_set("backtest_winner", w["strategy"] if w else None)
    return {"winner": w["strategy"] if w else None}


def bootstrap_job():
    """First start on an empty server: your saved trades, the price history that ships with the app, the days
    after it from NSE, corporate actions, then the daily scan."""
    if cloud.enabled():
        _stage(0, 1, "Loading your saved trades")
        _step("Loading your saved trades from the database")
        cloud.ensure_ready()
    try:
        upto = history.load(progress=_stage(1, 20, "Loading saved price history", "parts"))
    except Exception as e:   # slower without it, but NSE has the same files
        log.exception("seed/history.zip could not be used")
        _step(f"The saved price history could not be used ({type(e).__name__}); downloading it from NSE instead")
        upto = None
    if upto:
        _step(f"Loaded the saved NSE price history up to {upto}")
        try:
            data_sync.sync_universe()   # the saved list may be older than NSE's latest change
        except Exception as e:
            _step(f"Nifty 500 list not refreshed ({type(e).__name__}); using the saved one")
    _step("Downloading the NSE files this server does not have yet (two-date checked)")
    stats = data_sync.sync_all(on_prices=_stage(20 if upto else 0, 25, "Downloading NSE price history", "files"),
                               on_actions=_stage(25, 35, "Checking splits and bonuses", "stocks", begin=False))
    _step(f"History sync: {stats}")
    return daily_pipeline(first_start=True)


def update_job():
    """The evening update, or the full setup when this server does not have its price history yet."""
    return ("daily", daily_pipeline) if history.enough() else ("bootstrap", bootstrap_job)


def import_seed():
    """Load backtest results produced on the full-history local copy (seed/backtests.json) if none exist."""
    from .config import SEED_DIR
    path = SEED_DIR / "backtests.json"
    if store.q1("SELECT 1 FROM backtests LIMIT 1") or not path.exists():
        return
    seed = json.loads(path.read_text(encoding="utf8"))
    with store.tx() as c:
        for r in seed["backtests"]:
            c.execute("INSERT INTO backtests (run_at,strategy,params,metrics,trades) VALUES (?,?,?,?,?)",
                      (r["run_at"], r["strategy"], r["params"], r["metrics"], r["trades"]))
    for k in ("active_strategy", "backtest_winner"):
        if seed.get(k):
            store.kv_set(k, seed[k])
    if store.kv_get("strategy_choice"):
        store.kv_set("active_strategy", store.kv_get("strategy_choice"))
    log.info("Imported %d seeded backtests (from %s)", len(seed["backtests"]), seed.get("exported_at"))


def scheduler():
    while True:
        try:
            if cloud.restore_waiting():       # asked for while another job was ending
                _run_job(*update_job())
            now = store.now_ist()
            exp = signals.expected_data_date(now)
            last = store.q1("SELECT data_date FROM scans WHERE status IN ('pick','no_trade') ORDER BY id DESC LIMIT 1")
            due = not history.enough() or now.time() >= datetime.strptime(f"{DAILY_SCAN_HOUR_IST}:{DAILY_SCAN_MINUTE_IST}", "%H:%M").time() \
                or exp < now.date()
            if due and (not last or last["data_date"] < exp.isoformat()):
                _run_job(*update_job())
        except Exception as e:
            log.warning("scheduler: %s", e)
        time.sleep(300)


def keepalive(url: str):
    """Ping our own public /healthz so a free Render instance never idles into sleep (which wipes its disk,
    and with it the paper-trade record and ~11 minutes of downloaded NSE history)."""
    import requests
    from .config import KEEPALIVE_MINUTES
    target = url.rstrip("/") + "/healthz"
    while True:
        time.sleep(KEEPALIVE_MINUTES * 60)
        try:
            requests.get(target, timeout=30)
        except Exception as e:
            log.warning("keep-alive ping failed: %s", e)


def _start():
    import os
    if os.environ.get("TT_NO_SCHEDULER"):
        return
    import_seed()
    cloud.start(busy=_job_lock.locked)   # loads your saved trades before the first page is served
    if not history.enough():
        _run_job("bootstrap", bootstrap_job)  # fresh server: saved trades and recent NSE history first
    if not getattr(app.state, "sched", None):
        app.state.sched = threading.Thread(target=scheduler, daemon=True)
        app.state.sched.start()
    from .config import KEEPALIVE
    url = os.environ.get("RENDER_EXTERNAL_URL")  # set by Render on web services
    if KEEPALIVE and url and not getattr(app.state, "keepalive", None):
        app.state.keepalive = threading.Thread(target=keepalive, args=(url,), daemon=True)
        app.state.keepalive.start()
        log.info("Keep-alive: pinging %s/healthz every few minutes", url)


# ---------------------------------------------------------------- API
class ActionIn(BaseModel):
    action: str
    price: float | None = None
    qty: int | None = None
    date: str | None = None
    reason: str | None = None


class OwnTradeIn(BaseModel):
    symbol: str
    price: float
    qty: int
    date: str | None = None


class HoldingsIn(BaseModel):
    text: str


class ChatIn(BaseModel):
    message: str


class WatchIn(BaseModel):
    symbol: str
    note: str = ""


class SettingsIn(BaseModel):
    capital: float | None = None


class StrategyIn(BaseModel):
    key: str


@app.get("/healthz")
def healthz():
    """Unauthenticated liveness check for the host (no data exposed)."""
    return {"ok": True}


@app.get("/api/nse-check")
def nse_check():
    """Can this server reach NSE? (Cloud data-centre IPs are often blocked.)"""
    from .nse import client
    out = {}
    d = signals.expected_data_date()
    for name, fn in (("archive_bhavcopy", lambda: client.bhavcopy(d)), ("api_holidays", client.holidays)):
        t = time.time()
        try:
            fn()
            out[name] = {"ok": True, "seconds": round(time.time() - t, 2)}
        except Exception as e:
            out[name] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}", "seconds": round(time.time() - t, 2)}
    return {"date": str(d), **out}


@app.get("/api/status")
def status():
    latest = data_sync.latest_data_date()
    try:
        exp = signals.expected_data_date().isoformat()
    except Exception:
        exp = None
    return {"latest_data": latest, "expected_data": exp, "fresh": bool(latest) and latest == exp,
            "last_sync": store.kv_get("last_sync"), "capital": store.kv_get("capital") or DEFAULT_CAPITAL,
            "active_strategy": signals.active_strategy()[0], "llm": llm.enabled(), "job": JOB, "saving": cloud.status(),
            "now_ist": store.now_ist().isoformat(), "universe": store.kv_get("universe_meta")}


@app.post("/api/run/{name}")
def run(name: str):
    job = {"daily": update_job(), "backtest": ("backtest", backtest_job)}.get(name)
    if not job:
        raise HTTPException(404)
    if not _run_job(*job):
        raise HTTPException(409, "Another job is running")
    return {"started": name}


@app.get("/api/today")
def today():
    sc = signals.latest_scan() or {}
    if sc:
        sc["last_scan"] = store.q1("SELECT run_at,status,data_date FROM scans ORDER BY id DESC LIMIT 1")
    return sc


def _next_session(d: str | None) -> str | None:
    """First trading day after an NSE data date (the day a new pick can be bought)."""
    if not d:
        return None
    hs = signals.holidays()
    x = date.fromisoformat(d) + timedelta(days=1)
    while not signals.is_trading_day(x, hs):
        x += timedelta(days=1)
    return x.isoformat()


@app.get("/api/live")
def live_all():
    """Live check of the shares you hold for real (open, real-money trades with NSE prices)."""
    return live.check_all()


@app.get("/api/live/{symbol}")
def live_one(symbol: str, price: float | None = None):
    """Live check for one symbol; pass ?price= to check a price typed by the user."""
    if price is not None and not price > 0:
        raise HTTPException(400, "price must be positive")
    return live.check(symbol, price)


@app.get("/api/home")
def home():
    """Everything the Today screen needs in one call: the scan in brief, positions with next steps, record."""
    sc = signals.latest_scan() or {}
    reg = dict(sc.get("regime") or {})
    reg.pop("history", None)
    data_date = reg.get("date") or (sc.get("freshness") or {}).get("expected")
    key, m = signals.active_strategy()
    full = (m or {}).get("full", {})
    pos = tracker.positions()
    return {
        "status": sc.get("status"), "message": sc.get("message"), "run_at": sc.get("run_at"),
        "data_date": data_date, "next_session": _next_session(data_date) if sc.get("status") == "pick" else None,
        "regime": reg, "pick": sc.get("pick") if sc.get("status") == "pick" else None,
        "checked": sc.get("checked", []), "setups": (sc.get("setups") or [])[:6],
        "portfolio_caps": sc.get("portfolio_caps"), "capital": store.kv_get("capital") or DEFAULT_CAPITAL,
        "positions": [x for x in pos if x["origin"] != "holding"], "holdings": [x for x in pos if x["origin"] == "holding"], "summary": tracker.summary(),
        "strategy": {"key": key, "name": BY_KEY[key].name if key in BY_KEY else key,
                     "win_rate": full.get("win_rate"), "expectancy": full.get("expectancy"),
                     "cagr": full.get("cagr_after_cost_tax"), "bench_cagr": full.get("bench_cagr")},
    }


@app.get("/api/visuals")
def visuals():
    """Numbers for the charts on Today and My trades. Separate from /api/home so the page shows first."""
    return charts.dashboard((signals.latest_scan() or {}).get("regime") or {})


@app.get("/api/series")
def series(symbols: str, days: int = 120):
    """Split-adjusted closing prices, for the small price charts."""
    return charts.series([x.strip().upper() for x in symbols.split(",") if x.strip()], days)


@app.get("/api/scans")
def scans(limit: int = 30):
    return store.q("SELECT id,data_date,run_at,status,json_extract(result,'$.message') message FROM scans ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/calls")
def calls(status: str | None = None):
    sql = "SELECT * FROM calls"
    args: tuple = ()
    if status:
        sql += " WHERE status IN (%s)" % ",".join("?" * len(status.split(",")))
        args = tuple(status.split(","))
    rows = store.q(sql + " ORDER BY id DESC", args)
    for r in rows:
        plan = json.loads(r.pop("plan"))
        r["whatif"] = json.loads(r["whatif"]) if r.get("whatif") else None
        r["plan_summary"] = {k: plan.get(k) for k in ("buy_zone", "no_chase_above", "target1", "target2", "strategy_name", "data_date")}
        if r["status"] == "closed" and r["entry_price"]:
            r["pnl"] = round(r["realized"] - r["entry_price"] * r["qty"] - r["charges"], 2)
            r["ret"] = r["pnl"] / (r["entry_price"] * r["qty"])
        elif r["status"] == "open" and r["entry_price"] and r["last_price"]:
            r["unrealized"] = round((r["last_price"] - r["entry_price"]) * r["qty_open"] + r["realized"]
                                    - r["entry_price"] * (r["qty"] - r["qty_open"]) - r["charges"], 2)
            r["ret"] = r["last_price"] / r["entry_price"] - 1
    return rows


@app.post("/api/calls")
def add_own_trade(t: OwnTradeIn):
    """Record a trade the user made at the broker, picked by the app or not."""
    sym = analysis.resolve_symbol(t.symbol) if t.symbol.strip() else None
    if not sym:
        raise HTTPException(404, f"'{t.symbol.strip()}' was not found in NSE data. Use the NSE symbol, such as MCX.")
    try:
        out = tracker.add_own(sym, t.price, t.qty, t.date)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not os.environ.get("TT_NO_SCHEDULER"):   # follow it from the buy date to today, in the background
        threading.Thread(target=_safe_walk, args=(out["id"],), daemon=True).start()
    return out


@app.post("/api/holdings")
def add_holdings(h: HoldingsIn):
    """Shares you already hold, pasted as a list (tt/holdings.py)."""
    try:
        out = holdings.add_many(h.text[:20000])
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not os.environ.get("TT_NO_SCHEDULER"):   # the first check of each, in the background
        threading.Thread(target=_safe_walk, args=(None,), daemon=True).start()
    return {"items": out}


def _safe_walk(cid: int | None):
    try:
        tracker.update_all(red_flag_check=False, only=cid)
    except Exception as e:
        log.warning("first update of call %s failed: %s", cid, e)


@app.delete("/api/calls/{cid}")
def remove_own_trade(cid: int):
    try:
        tracker.remove_own(cid)
    except tracker.CallNotFound as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/calls/{cid}")
def call(cid: int):
    r = store.q1("SELECT * FROM calls WHERE id=?", (cid,))
    if not r:
        raise HTTPException(404)
    r["plan"] = json.loads(r["plan"])
    tradeplan.fix_exit_text(r["plan"])
    r["events"] = store.q("SELECT * FROM call_events WHERE call_id=? ORDER BY id", (cid,))
    r["average_ok"] = tracker.averaging_allowed(r)[0]
    r["whatif"] = json.loads(r["whatif"]) if r.get("whatif") else None
    return r


@app.post("/api/calls/{cid}/action")
def call_action(cid: int, a: ActionIn):
    try:
        if a.action in ("buy", "sell", "average") and not (a.price and a.price > 0):
            raise ValueError("a positive price is required")
        out = tracker.manual(cid, a.action, a.price or 0.0, a.qty, a.date, a.reason)
        if a.action == "cancel" and not os.environ.get("TT_NO_SCHEDULER"):   # what-if, in the background
            threading.Thread(target=_safe_update_skipped, daemon=True).start()
        return out
    except tracker.CallNotFound as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


def _safe_update_skipped():
    try:
        tracker.update_skipped()
    except Exception as e:
        log.warning("what-if update failed: %s", e)


@app.get("/api/skipped")
def skipped():
    return tracker.skipped_summary()


@app.get("/api/summary")
def summary():
    return tracker.summary()


@app.get("/api/dashboard")
def dashboard(from_: str | None = Query(None, alias="from"), to: str | None = None):
    try:
        return {**tracker.dashboard(from_, to), "holdings": [x for x in tracker.positions() if x["origin"] == "holding"]}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/api/price/{symbol}")
def price(symbol: str):
    sym = symbol.strip().upper()
    row = store.q1("SELECT close, date FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 1", (sym,))
    if not row:
        raise HTTPException(404, f"no prices for symbol '{sym}'")
    log_row = store.q1("SELECT fetched_at FROM sync_log WHERE kind='bhav' AND status='ok' AND date=?", (row["date"],))
    return {"symbol": sym, "close": row["close"], "price_date": row["date"],
            "fetched_at": log_row["fetched_at"] if log_row else None}


@app.get("/api/watchlist")
def watchlist():
    rows = store.q("SELECT * FROM watchlist ORDER BY added_at DESC")
    for r in rows:
        px = store.q("SELECT date, close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 2", (r["symbol"],))
        if px:
            r["close"], r["date"] = px[0]["close"], px[0]["date"]
            r["chg"] = (px[0]["close"] / px[1]["close"] - 1) if len(px) > 1 and px[1]["close"] else None
        u = store.q1("SELECT name, industry FROM universe WHERE symbol=?", (r["symbol"],))
        r.update(u or {})
    sc = signals.latest_scan() or {}
    return {"manual": rows, "upcoming": sc.get("upcoming", []), "to_average": tracker.to_average(),
            "signals": sc.get("signals_by_strategy", {}), "data_date": (sc.get("regime") or {}).get("date")}


@app.post("/api/watchlist")
def watch_add(w: WatchIn):
    sym = analysis.resolve_symbol(w.symbol)
    if not sym:
        raise HTTPException(404, "symbol not found in NSE data")
    with store.tx() as c:
        c.execute("INSERT OR REPLACE INTO watchlist VALUES (?,?,?,?)", (sym, store.now_ist().isoformat(), "manual", w.note))
    return {"symbol": sym}


@app.delete("/api/watchlist/{sym}")
def watch_del(sym: str):
    with store.tx() as c:
        c.execute("DELETE FROM watchlist WHERE symbol=?", (sym.upper(),))
    return {"ok": True}


@app.get("/api/analyse/{q}")
def analyse(q: str):
    sym = analysis.resolve_symbol(q)
    if not sym:
        raise HTTPException(404, "symbol not found")
    a = analysis.analyse(sym)
    if not a.get("error"):
        from . import verdict
        v = verdict.verdict(a)
        a["verdict"] = {"verdict": v.get("verdict"), "reasons": v.get("reasons"), "duration": v.get("expected_duration")}
    return a


@app.get("/api/search")
def search(q: str):
    ql = f"%{q.upper()}%"
    return store.q("SELECT symbol, name FROM universe WHERE symbol LIKE ? OR UPPER(name) LIKE ? ORDER BY symbol LIMIT 15", (ql, ql))


@app.get("/api/backtests")
def backtests():
    rows = store.q("""SELECT b.* FROM backtests b JOIN (SELECT strategy, MAX(id) id FROM backtests GROUP BY strategy) m
                      ON b.id = m.id ORDER BY b.strategy""")
    active = signals.active_strategy()[0]
    out = []
    active_trades: list = []
    for r in rows:
        params = json.loads(r["params"])
        eq = params.pop("equity", [])
        eq = [e for e in eq if e[0] >= FIRST_TRADABLE] or eq     # before that it only warms up, holding cash
        step = max(1, len(eq) // 250)
        s = BY_KEY.get(r["strategy"])
        trades = store.loads(r["trades"])
        out.append({"strategy": r["strategy"], "name": s.name if s else r["strategy"], "description": s.description if s else "",
                    "rules": s.rules if s else [], "run_at": r["run_at"], "params": params,
                    "metrics": json.loads(r["metrics"]), "equity": eq if r["strategy"] == active else eq[::step],
                    "bench": charts.benchmark([e[0] for e in eq], eq[0][1]) if r["strategy"] == active and eq else [],
                    "trades": trades if r["strategy"] == active else [], "trades_sample": trades[-40:]})
        if r["strategy"] == active:
            active_trades = trades
    return {"results": out, "active": active, "winner": store.kv_get("backtest_winner"), "trades": active_trades}


@app.get("/api/backtests/trades")
def backtest_trades():
    key = signals.active_strategy()[0]
    r = store.q1("SELECT trades FROM backtests WHERE strategy=? ORDER BY id DESC LIMIT 1", (key,))
    return {"strategy": key, "trades": store.loads(r["trades"]) if r else []}


@app.post("/api/strategy/active")
def set_active(s: StrategyIn):
    if s.key not in BY_KEY:
        raise HTTPException(404)
    store.kv_set("active_strategy", s.key)
    store.kv_set("strategy_choice", s.key)   # your choice: kept across restarts
    return {"active": s.key}


@app.post("/api/settings")
def settings(s: SettingsIn):
    if s.capital is not None:
        if s.capital < 10000:
            raise HTTPException(400, "capital too small")
        store.kv_set("capital", s.capital)
    return {"capital": store.kv_get("capital") or DEFAULT_CAPITAL}


@app.get("/api/backups")
def backups():
    return {"enabled": cloud.enabled(), "keep": backup.KEEP, "items": cloud._state["backups"],
            "error": cloud._state["backup_error"]}


def _as_file(doc: dict) -> JSONResponse:
    name = f"trade-tracker-{doc['made_at'][:10]}.json"
    return JSONResponse(doc, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/backups/current")
def backup_current():
    """Everything you entered, as a file, as of now."""
    return _as_file(backup.current())


def _saved_backup(bid: int) -> dict:
    if not cloud.enabled():
        raise HTTPException(404, "no such backup")
    try:
        doc = cloud._remote.read_backup(bid)
    except cloud.Unavailable as e:
        raise HTTPException(503, f"The backup could not be read: {e}.")
    if not doc:
        raise HTTPException(404, "no such backup")
    return doc


@app.get("/api/backups/{bid}")
def backup_get(bid: int):
    return _as_file(_saved_backup(bid))


def _restore(doc: dict) -> dict:
    n = backup.counts(doc)
    if not _job_lock.acquire(blocking=False):   # never swap the trades under a running job
        cloud.restore_later(doc)
        return {"status": "waiting", **n}
    try:
        cloud.restore(doc)
    except cloud.Unavailable as e:
        raise HTTPException(503, f"Not restored: {e}.")
    finally:
        _job_lock.release()
    return {"status": "restored", **n}


@app.post("/api/backups/restore")
def backup_restore_file(doc: dict = Body(...)):
    try:
        return _restore(backup.check(doc))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/backups/{bid}/restore")
def backup_restore(bid: int):
    return _restore(_saved_backup(bid))


@app.get("/api/sources")
def sources():
    summ = store.q("SELECT kind, status, COUNT(*) n, MIN(date) first, MAX(date) last FROM sync_log GROUP BY kind, status")
    recent = store.q("SELECT * FROM sync_log ORDER BY date DESC, kind LIMIT 30")
    rejected = store.q("SELECT * FROM sync_log WHERE status='date_mismatch' ORDER BY date DESC LIMIT 50")
    return {"summary": summ, "recent": recent, "rejected": rejected, "universe": store.kv_get("universe_meta"),
            "holidays_url": (store.kv_get("holidays") or {}).get("url")}


@app.post("/api/chat")
def chat_post(c: ChatIn):
    try:
        return chat.handle(c.message)
    except Exception as e:
        rid = uuid4().hex[:8]
        log.exception("Chat error (ref %s)", rid)
        return {"text": _friendly_error(e, rid, chat=True)}


@app.get("/api/chat")
def chat_hist(limit: int = 60):
    return list(reversed(store.q("SELECT * FROM chat ORDER BY id DESC LIMIT ?", (limit,))))


@app.post("/api/pdf/call/{cid}")
def pdf_call(cid: int):
    r = store.q1("SELECT plan, signal_date FROM calls WHERE id=?", (cid,))
    if not r:
        raise HTTPException(404)
    sc = store.q1("SELECT result FROM scans WHERE data_date=? AND status='pick' ORDER BY id DESC LIMIT 1", (r["signal_date"],))
    saved = json.loads(r["plan"])
    tradeplan.fix_exit_text(saved)
    return {"pdf": pdf.plan_pdf(saved, json.loads(sc["result"]) if sc else None)}


@app.get("/api/pdf/{fname}")
def pdf_get(fname: str):
    path = (REPORTS_DIR / fname).resolve()
    if path.parent != REPORTS_DIR.resolve() or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf", filename=fname, content_disposition_type="inline")


app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    import os
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("TT_HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
