"""Compare day-after-signal entry rules (buy at the open vs limit orders vs waiting for a dip).

Usage (needs the full local history):  python scripts/entry_study.py S3 S3R
Writes data/entry_study.json (git-ignored). Results are summarised in README "Entry rules".
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tt import backtest  # noqa: E402
from tt.config import DATA_DIR, STOP_ATR, TRAIL_ATR  # noqa: E402
from tt.market import compute_indicators, load_panel  # noqa: E402
from tt.strategies import BY_KEY  # noqa: E402

t = time.time()
p = load_panel(); compute_indicators(p)
print("panel", p.close.shape, round(time.time() - t), "s", flush=True)
variants = [("open", 0.0), ("limit", 0.25), ("limit", 0.0), ("limit", -0.25), ("limit", -0.5), ("limit", -1.0),
            ("dip", 0.25), ("dip", 0.5), ("dip", 1.0)]
out = {}
for key in sys.argv[1:] or ["S3"]:
    s = BY_KEY[key]
    for mode, k in variants:
        name = f"{key} {mode} {k:+.2f}"
        res = backtest.run(s, p, entry=mode, entry_k=k)
        row = {"missed": res["missed"]}
        for per, (a, b) in backtest.PERIODS.items():
            m = backtest.metrics(res, p, a, b)
            row[per] = {x: m.get(x) for x in ("trades", "win_rate", "expectancy", "avg_r", "cagr_after_cost_tax",
                                              "max_drawdown", "profit_factor")}
        sens = []
        for f in (0.8, 1.2):
            r2 = backtest.run(s, p, stop_atr=STOP_ATR * f, trail_atr=TRAIL_ATR * f, entry=mode, entry_k=k)
            sens.append(backtest.metrics(r2, p, backtest.FIRST_TRADABLE).get("cagr_after_cost_tax"))
        row["sens_cagr"] = sens
        out[name] = row
        f, e, r = row["full"], row["early"], row["recent"]
        fmt = lambda v: "-" if v is None else f"{v:6.1%}"
        print(f"{name:20s} trades {f['trades']:4d} missed {row['missed']:4d} win {fmt(f['win_rate'])} exp {fmt(f['expectancy'])} "
              f"cagr {fmt(f['cagr_after_cost_tax'])} early {fmt(e.get('cagr_after_cost_tax'))} recent {fmt(r.get('cagr_after_cost_tax'))} "
              f"dd {fmt(f['max_drawdown'])} sens {fmt(sens[0])}/{fmt(sens[1])}", flush=True)
with open(DATA_DIR / "entry_study.json", "w") as fh:
    json.dump(out, fh, indent=1, default=float)
