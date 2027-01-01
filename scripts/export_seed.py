"""Export the latest backtest results (one per strategy) to seed/backtests.json, the Nifty 500 closes to
seed/index_history.json, and each strategy's past
record on every stock (every buy signal it gave since 2021, traded by the same rules) to seed/stock_records.json.

Run on the local copy that has full NSE history, after Strategy Lab -> Run backtests:
    python scripts/export_seed.py
Commit the files; fresh cloud servers import it on first start (they keep too little history to backtest).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tt import store  # noqa: E402
from tt.config import SEED_DIR  # noqa: E402


def main() -> None:
    rows = store.q("""SELECT b.run_at, b.strategy, b.params, b.metrics, b.trades FROM backtests b
                      JOIN (SELECT strategy, MAX(id) id FROM backtests GROUP BY strategy) m ON b.id = m.id
                      ORDER BY b.strategy""")
    if not rows:
        sys.exit("No backtests in the local database. Run Strategy Lab -> Run backtests first.")
    out = {"exported_at": store.now_ist().isoformat(),
           "note": "Backtests run locally on full NSE history (Jan 2020 - latest).",
           "active_strategy": store.kv_get("active_strategy"),
           "backtest_winner": store.kv_get("backtest_winner"),
           "backtests": rows}
    SEED_DIR.mkdir(exist_ok=True)
    path = SEED_DIR / "backtests.json"
    path.write_text(json.dumps(out), encoding="utf8")
    print(f"Wrote {len(rows)} strategies to {path} (active {out['active_strategy']}, winner {out['backtest_winner']})")
    export_index_history()
    export_stock_records()


def export_index_history() -> None:
    """Nifty 500 closes since 2021, for the "strategy or index" chart: a cloud server keeps only ~1.5 years."""
    from tt.backtest import FIRST_TRADABLE
    from tt.config import REGIME_INDEX
    rows = store.q("SELECT date, close FROM index_prices WHERE name=? AND date >= ? ORDER BY date", (REGIME_INDEX, FIRST_TRADABLE))
    path = SEED_DIR / "index_history.json"
    path.write_text(json.dumps({"name": REGIME_INDEX, "source": "NSE daily index close files (ind_close_all)",
                                "close": {r["date"]: r["close"] for r in rows}}, separators=(",", ":")), encoding="utf8")
    print(f"Wrote {len(rows)} closes to {path} ({path.stat().st_size // 1024} KB)")


def export_stock_records() -> None:
    """A cloud server keeps ~1.5 years of prices, too little to replay a stock's record from 2021 itself."""
    from tt import backtest
    from tt.market import compute_indicators, load_panel
    from tt.strategies import BY_KEY
    p = load_panel()
    compute_indicators(p)
    keep = ("since", "until", "trades", "wins", "losses", "win_rate", "avg_gain", "avg_loss", "avg_ret", "best",
            "worst", "avg_hold_days", "recent")
    records: dict[str, dict] = {}
    for key, s in BY_KEY.items():
        pre = backtest.precompute(s, p)
        records[key] = {}
        for sym in p.close.columns:
            r = backtest.stock_record(s, p, sym, pre=pre)
            # a stock it never bought is kept too: "no trades since 2021" is part of its record
            records[key][sym] = ({k: r[k] for k in keep} if r["trades"] else
                                 {"since": r["since"], "until": r["until"], "trades": 0, "wins": 0, "losses": 0, "recent": []})
        print(f"{key}: {sum(1 for v in records[key].values() if v['trades'])} of {len(records[key])} stocks traded", flush=True)
    path = SEED_DIR / "stock_records.json"
    path.write_text(json.dumps({"exported_at": store.now_ist().isoformat(), "records": records},
                               separators=(",", ":")), encoding="utf8")
    print(f"Wrote {path} ({path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
