# Handoff: Trade Tracker rebuild

Last updated **14 Dec 2026**. Read this first when picking the project up. For usage, see `README.md`.

## Where things stand

| Item | State |
|---|---|
| Code | Branch `rebuild/quant-trade-tracker`, pushed. Commits `a9b24ef` (rebuild) and `be59c76` (login and Render support), plus this docs commit |
| Pull requests | PR #1 (rebuild) and the 30 Nov follow-up PR (strategy rules + dashboard redesign) are **merged into `main`**. The branch `rebuild/quant-trade-tracker` is kept because Render deploys from it |
| Tests | `python -m pytest -q` gives **111 passed** (110 and 1 skipped without `psycopg`) (all offline) |
| Live site | https://trade-tracker-nse.onrender.com: Render **free** Web Service `trade-tracker-nse` (id `srv-dc28hlt6e07s73b32rlg`, Ohio), deployed from the branch above. Login: any username plus `TT_PASSWORD` from the service's Environment tab |
| Other Render service | `ttd-1` (Docker) already existed in the account; untouched |
| Local copy | Full history Jan 2020 – 2 Dec 2026 in `data/tracker.db` (~570 MB, git-ignored). **The local app is not running now.** Start it with `python -m tt.app` |
| Active strategy | **S3, pullback in an uptrend** (robust winner) |
| First pick (paper) | **Piramal Pharma (PPLPHARMA)**, signal on 23 Nov 2026: buy zone ₹234.80–239.00, stop ₹215.85, T1 ₹268.45, T2 ₹300, 80 shares at half size |
| Local calls (NSE close 2 Dec) | #1 HONASA (S2): cancelled before any fill. Open, all paper except #2: #2 PPLPHARMA (23 Nov) 80 @ ₹228.00, switched to *live* on 30 Nov; #6 ENGINERSIN (25 Nov, caught up) 106 @ ₹288.00; #7 SONACOMS (27 Nov, caught up) 26 @ ₹880.00; #3 ADANIPORTS (30 Nov) 26 @ ₹1,865.00; #4 CUB (1 Dec, caught up) 143 @ ₹230.10. #5 GABRIEL (2 Dec): *planned*, buy zone ₹1,434.55–1,467.25, stop ₹1,287.50, 10 shares. All five open calls were in profit at the 2 Dec close |

## What was built (summary)

1. **Research to plan.** The starting point was the user's core-satellite research report. It recommends an index core, a rule-based momentum or swing satellite, no averaging into stock-specific problems, and paper trading first. The app implements the satellite.
2. **Old app removed.** The hard-coded Node app (`server.js`, `public/`, `scan_*.py`, old `render.yaml`) was replaced. Its trade notes (Coal India, Power Grid, Apollo) remain in git history before `a9b24ef`.
3. **Data layer** (`tt/nse.py`, `tt/data_sync.py`): Tier-1 NSE sources only, each file two-date checked.
   - The checks rejected 87 holiday files, plus 3 April-2023 index files that NSE published with day and month swapped.
   - Splits and bonuses come from NSE's corporate-actions API (`tt/corp_actions.py`), because bhavcopy `PREV_CLOSE` is unadjusted. A factor is applied only when the ex-date price move confirms it, with factors combined per ex-date.
   - Preference-share "bonuses" (e.g. TVS Motor NCRPS) are ignored.
4. **Strategy discovery** (`tt/strategies.py`, `tt/backtest.py`): 8 rule sets, using the same plan rules as the live picks.
   - Costs: STT, stamp, exchange, SEBI, GST, DP charges and slippage.
   - Tax: 20% STCG per financial year.
   - Results are measured from Jan 2021, including an idle-cash scenario and ±20% robustness.
5. **Daily engine** (`tt/signals.py`, `tt/tradeplan.py`, `tt/news.py`, `tt/confidence.py`):
   - regime gate;
   - gates: ASM/GSM, F&O ban, results blackout, red flags;
   - second-source price cross-check against the UDiFF file;
   - results and shareholding from NSE XBRL;
   - Tier-2 press as context only;
   - confidence-scored facts with links.
6. **Tracker** (`tt/tracker.py`): paper fills, T1/T2 partial exits, breakeven, trailing stop, regime-OFF tightening, the day-45 time exit, cause-of-fall analysis, one-tranche averaging alerts, and manual actions.
7. **Web app** (`tt/app.py`, `web/`): tabs Today, Calls, Watchlist, Strategy Lab, Chat and Data & Sources, plus PDF reports, an optional free LLM with a number guard, and HTTP Basic login.
8. **Parallel agents.**
   - One agent wrote `tests/test_api.py` (14 offline end-to-end tests). It fixed 4 tracker bugs: replaying history from a non-trading date, sessions and held-days on non-trading dates, ₹0 or negative manual trades, and cancelling open positions.
   - Another agent hardened the frontend: null-guards, empty states, 375 px layout, keyboard and focus, and contrast.
9. **Deployment.** `/healthz`, `/api/nse-check`, a cloud bootstrap with recent history only, the seed import, and `0.0.0.0:$PORT` binding.
   - The Render Blueprint flow wanted a payment card, so a plain free Web Service was created instead. No card was entered.
   - NSE access from Render was verified: 760 files and 501 corporate-action calls, 0 errors. The live first scan matched the local pick.

## Key decisions and why

- **The winner rule is the best worst-period CAGR** among rule sets that are positive in both periods and robust to ±20% stops. The first rule (recent expectancy) picked S2 on a hair-thin margin even though S3 was better on almost every measure.
- **Honest benchmark.** No rule set beat Nifty 500 buy-and-hold over 2021–2026 after costs and tax: S3 7.3% vs 13.2%, with a deeper drawdown, −22% vs −19%. The Strategy Lab says so. This supports the research plan's "small satellite" framing; it doesn't prove the plan wrong.
- **Paper trading first**, as the user asked. The live track record starts with PPLPHARMA.
- **Never present stale data as new.** A stale scan never shows an old pick; old official filings are "background", not decision inputs.
- **No secrets in chat or code.** The Render password is generated by Render; the local password lives in `.env` (git-ignored).

## 30 Nov 2026 update

Closed the open items from the "strategy rules" review and the earlier gaps list:

- **Relative strength vs Nifty** (`rs63`, `rs126` in `tt/market.py`; strategy **S3R**). Backtested; it made every measure slightly worse than S3 (CAGR 6.4% vs 7.3%, 2024–now 2.3% vs 3.6%), so S3 stays active.
- **Quality check** (`news.quality_gate`): blocks a loss-making latest quarter or profit down >25% YoY; a smaller fall or unreadable results is a warning. Live only, not backtested (no point-in-time results history); debt not checked.
- **Portfolio caps in the live scan** (`signals.portfolio_caps`): 8 open or planned, 2 per industry, 8 new entries per month. The monthly cap is now also in the backtest; it skips 8 S3 trades and costs ~0.4 pp of CAGR (7.8% → 7.3%).
- **Tracker:** a call that closes or expires records the session it ended on in `last_date` / `last_price`. An unknown call id returns 404.
- **FastAPI** start-up moved to a lifespan handler (no deprecation warning). Unused `CLOUD` removed.
- Backtests re-run on data to 26 Nov and `seed/backtests.json` re-exported.
- **Dashboard redesign** (`web/`): five screens (Today, My trades, Stocks, Results, Ask), with Data & sources linked from the header. Today is built around a trade ticket and a "What to do" list from the new `/api/home` endpoint, which uses `tracker.positions()` / `tracker.next_steps()`. "I bought it" switches a call to real money and logs the fill. Phones get a bottom bar, and dark mode follows the system.

## 2 Dec 2026 update: missed evenings and the sleeping live site

**Problem.** The live site lost its paper calls and was slow to open. A free Render instance sleeps after 15 idle minutes, and each sleep wipes its disk. Every visit then started with an ~11-minute history download, and calls made on earlier evenings were gone. Locally, the evenings the app was not running (25 Nov, 27 Nov, 1 Dec) had no scan at all, so no call was made for them.

**Fix.**
- **Catch-up replay** (`signals.missed_sessions`, `run_scan(as_of=...)`, `tracker.update_all(as_of=...)`, `market.load_panel(end=...)`). Each pipeline run replays every session since `TT_TRACK_START` that has verified NSE files but no completed scan, oldest first. For each one it walks the tracker to that day, then scans with data only up to that day. Point-in-time differences:
  - F&O ban list: uses that day's list.
  - Results filings and press: only items published by that day.
  - ASM/GSM: NSE publishes no history, so the current lists are used.
  - FII/DII flows: left out.

  `update_all` never moves a call back in time. A test checks that a replay of the live scan's day gives the same plan.
- **Keep-awake:** on Render, the server pings its own `/healthz` every 10 minutes (`TT_KEEPALIVE=0` to disable).
- **Local record rebuilt on 2 Dec:**
  - three missed sessions were replayed: 25 Nov ENGINERSIN, 27 Nov SONACOMS, 1 Dec CUB;
  - today's scan picked GABRIEL;
  - the database was backed up first.

## 14 Dec 2026 update: live check in market hours

**Problem.** After the open, the owner couldn't tell whether to buy. Example: ABDL's plan said buy at ₹824 or lower, the price dipped to ₹812, and the question was whether to wait for lower.

**Built.**
- **Entry-rule backtest** (`backtest.run(entry=..., entry_k=...)`, `scripts/entry_study.py`). Buying at the open beat waiting for dips: dip rules cut the S3 win rate from 53% to 33–45%, and the 2024–now return to about 1% or less. README "Entry rules" has the table.
- **Live check** (`tt/live.py`): `decide()` turns a plan plus a price into buy now / wait / skip (not bought) or sell / book profit / hold (bought). Rules and thresholds are in the README "Live check" section.
- **Endpoints:** `GET /api/live` (pick plus every planned and open call) and `GET /api/live/{symbol}?price=` (typed price).
- **Chat:** `ABDL now`, `ABDL 812`, `should I buy ABDL at 812`, `live`.
- **Today screen:** a live card that refreshes every 30 seconds in market hours, has a price box per row, and offers optional browser alerts while the page is open.

**Price source caveat.** NSE's `quote-equity` API answered HTTP 403 from the local machine on 14 Dec, so live prices may be missing; it is untested from Render. The check then asks for a typed price, which always works. After a refusal, NSE is not asked again for 5 minutes, so the page stays fast.

## 20 Dec 2026 update: every pick explains itself

`tt/explain.py` builds `plan["explain"]` for each daily pick (`signals.run_scan`) and for any stock check (`analysis.analyse`):
- **reasons:** why this stock. Trend, the trigger (an RSI(2) dip for S3, a 52-week-high breakout for S2), its rank among today's signals and why any higher-ranked stock was skipped, and the strategy's tested record.
- **strategy:** a summary plus the full find / trigger / buy / exit / size rules, built from `config.py` so the text can't drift from the code.
- **conditions:** every rule with its actual value and met / not met / not checked. Groups: liquid uptrend, buy signal, market and portfolio, company checks.

- **history:** the strategy's own record on this stock. `backtest.stock_record` replays every earlier buy signal of that one stock with the full trading rules (`run(..., only=sym)`), one position at a time, from 2021 or from the stock's 200th session. The daily scan loads only ~1.5 years, so `explain.stock_history` reloads all saved history when the database has it (about 4 s). A cloud server has only ~1.5 years, so it uses `seed/stock_records.json` (every strategy x every stock, written by `scripts/export_seed.py`) when that covers a longer period. Re-run the export after a big history change.

The trade ticket, the chat's `today` answer and the PDF show it. Picks saved before this change have no `explain`, and the ticket falls back to the old checks list. The old `signals._why` (breakout-only wording, even for S3 picks) is gone.

## 20 Dec 2026 update: skipped trades are tracked

- Skipping needs a reason (`tracker.manual(..., "cancel", reason=...)`, API field `reason`, chat `skip 12 because ...`). It is saved in the new `calls.skip_reason` column; `store._migrate` adds new columns to an existing database.
- `tracker.what_if` follows a skipped plan with the same rules as the paper walk in `update_all`, without writing events, and stores the result in `calls.whatif`. The status is `waiting`, `not_filled`, `open` or `closed`, with P/L after charges. `update_all` refreshes unsettled ones every evening; skipping one also starts a background refresh. A test checks that a skipped twin ends exactly like the paper trade.
- Only skips with a reason count. Older cancellations, such as HONASA #1 locally (superseded by a strategy change on 23 Nov, stored as "cancelled by user"), are left out.
- `/api/skipped` (`tracker.skipped_summary`) feeds the Results card and chat `skipped`.

## Known gaps and open items

- **Live price feed.** NSE's quote API is best effort (403 locally on 14 Dec). A reliable feed means a broker market-data API, which needs the owner's account and usually a daily login. Alerts only fire while the page is open; phone push alerts (for example Telegram) are not built.

- **Free Render tier.** The disk is wiped on every restart or deploy. `TT_DATABASE_URL` (free Neon Postgres, `tt/cloud.py`) keeps trades, skips, scans, watchlist, capital and chat; without it hand-entered data is lost. `seed/history.zip` (`tt/history.py`) replaces most of the download. Staying awake uses up to 744 of the account's 750 free hours a month, shared with `ttd-1`. Restart time on Render itself is not measured yet.
- **Not backtested:** the averaging rule, the quality check and the F&O open-interest context. Demergers are not adjusted.
- **Survivorship bias:** the backtest uses today's Nifty 500 list. Point-in-time membership could be rebuilt from NSE index-change notices.
- **Untested at scale:** the optional LLM path (no key configured) and Tier-2 press parsing on many stocks.

## How to operate

```powershell
python -m tt.app                      # local app at http://localhost:8000 (runs the daily scan after 18:45 IST)
```

```powershell
python -m tt.data_sync                # catch up NSE history manually
```

```powershell
python -m pytest -q                   # 111 tests, offline
```

**Refreshing the live site's backtest results:**
1. Locally, open Strategy Lab → **Run backtests**.
2. Run `python scripts/export_seed.py`.
3. Commit the changed files in `seed/` and push. Render redeploys from `rebuild/quant-trade-tracker` and imports it on first start.

**Deploy branch:** the live service deploys from `rebuild/quant-trade-tracker`, not `main`. Keep that branch, or switch the branch in Render → Settings before deleting it.

## Suggested next steps

**First:** during market hours, open the Today screen and check whether the live card gets NSE prices on the live site. If it doesn't, type prices or choose a broker feed to add.

1. Run the local app every evening, or leave it running, and paper-trade for 30+ calls before risking money. Then compare live expectancy with the backtest in the Calls tab.
2. Before the first push of the database version: owner runs `python scripts/save_live_copy.py`, then restores that file on the new version (Data & sources). Owner: create the Neon database and set `TT_DATABASE_URL` in Render (steps in README). Refresh `seed/history.zip` every few months.
3. Check that `ttd-1` is not using free hours, or suspend it, so the keep-awake site stays within Render's 750 hours.

## Holdings (1 Jan 2027)

`tt/holdings.py` follows shares bought without a signal (`calls.origin = 'holding'`): levels from the close on the day they are added, one answer each evening, kept out of the record and the 8 places. Entered under My trades -> Add many at once. The owner's own list is in `data/holdings.txt` (git-ignored: keep it out of the repository).

## Redesign (1 Jan 2027)

- New look for every screen: left menu, light and dark, most important things first on Today. All charts are hand-written SVG in `web/charts.js` (no library); the colours were checked for colour-blind readers in both modes.
- `tt/charts.py` feeds them through `/api/visuals` and `/api/series`. Read-only and split-adjusted, from stored prices; nothing is downloaded.
- **Worth of my shares** uses the shares held now at past closes (buy dates are often unknown), so it is not a record of the account. Shares without NSE prices are left out and the page says so.
- Fixed on the way: profit already booked at a target on a trade that is still open was missing from My trades; open profit is now after charges.
