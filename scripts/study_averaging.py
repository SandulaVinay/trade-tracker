"""Does it pay to hold or average a falling stock? Measured on the local NSE history (read-only, about a minute).

    python scripts/study_averaging.py

Every stock trading over Rs 1 crore a day is sampled every 21 sessions and grouped by its trend that day. Printed: its
return over the next 60 sessions, and that return minus the median stock's over the same days. Needs the full
history (data/tracker.db from 2020). Stocks that stopped trading within the 60 sessions drop out, which flatters the
falling groups. The samples overlap in time, so read the differences as a direction, not an exact size.
tt/holdings.py uses the result: no averaging in a downtrend.
"""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tt import config  # noqa: E402

AHEAD = 60


def adjusted(c: sqlite3.Connection, close: pd.DataFrame) -> pd.DataFrame:
    """Undo splits and bonuses, when the price move on the day confirms them."""
    f = pd.DataFrame(1.0, index=close.index, columns=close.columns)
    for s, day, x in c.execute("SELECT symbol, ex_date, factor FROM corp_actions WHERE factor > 0"):
        k = close.index.searchsorted(pd.Timestamp(day))
        if s in f.columns and 0 < k < len(close):
            before, now = close[s].iloc[:k].dropna(), close[s].iloc[k]
            if len(before) and pd.notna(now) and 0.6 * x <= now / before.iloc[-1] <= 1.6 * x:
                f.iat[k, f.columns.get_loc(s)] *= x
    return close * f[::-1].cumprod()[::-1].shift(-1).fillna(1)


def main() -> None:
    c = sqlite3.connect(f"file:{Path(config.DB_PATH).as_posix()}?mode=ro", uri=True)
    d = pd.read_sql("SELECT symbol, date, close, turnover_lacs t FROM prices WHERE series IN ('EQ','BE')", c, parse_dates=["date"])
    d = d.drop_duplicates(["symbol", "date"])
    close, turnover = (d.pivot(index="date", columns="symbol", values=k) for k in ("close", "t"))
    close = close.loc[:, close.notna().sum() > 300]
    a = adjusted(c, close)
    s20, s50, s200 = (a.rolling(k).mean() for k in (20, 50, 200))
    off = a / a.rolling(252, min_periods=200).max() - 1
    jump = (a.pct_change(fill_method=None).abs() > 0.45).rolling(AHEAD).max().shift(-AHEAD) > 0   # an unconfirmed split
    nxt = (a.ffill(limit=10).shift(-AHEAD) / a - 1).where(~jump)
    ok = (turnover[close.columns].rolling(20).median() >= 100) & s200.notna()
    typical = nxt.where(ok).median(axis=1)
    up, down = (a > s200) & (s50 > s200), (a < s200) & (s50 < s200)
    bounce = (a > s20) & (a.rolling(5).min() > a.rolling(10).min().shift(5))     # above the 20-day average, higher low
    groups = {"uptrend": up, "in between": ~up & ~down, "downtrend": down, "downtrend, 35%+ below its high": down & (off < -0.35),
              "  the same, first bounce": down & (off < -0.35) & bounce}
    days = range(260, len(a) - AHEAD, 21)
    print(f"{len(days)} sample days, {a.index[days[0]].date()} to {a.index[days[-1]].date()}, {a.shape[1]} stocks")
    print(f"{'':34s}{'samples':>8s}{'median':>9s}{'vs typical':>12s}{'rose':>7s}{'days better':>13s}")
    for name, m in groups.items():
        raw, rel, better = [], [], []
        for i in days:
            x = nxt.iloc[i][(m & ok).iloc[i]].dropna()
            if len(x) > 4:
                raw += x.tolist()
                rel += (x - typical.iloc[i]).tolist()
                better.append(x.median() > typical.iloc[i])
        raw = np.array(raw)
        print(f"{name:34s}{len(raw):8d}{np.median(raw):+9.1%}{np.median(rel):+12.1%}{(raw > 0).mean():7.0%}{np.mean(better):13.0%}")


if __name__ == "__main__":
    main()
