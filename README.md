# Trade Tracker: rules-based NSE swing picks with a paper-trading tracker

A web app that runs every trading evening. It:

1. **Downloads official NSE files**: the bhavcopy with delivery %, index closes, F&O, surveillance lists and company filings. It accepts a file only if the **date in its name equals the date inside it** and equals the expected trading day (the two-date check).
2. **Checks the market regime.** Nifty 500 vs its 200-DMA, plus breadth: the share of Nifty 500 stocks above their own 200-DMA.
3. **Applies the robust strategy chosen by the backtest** through these gates: liquidity, trend, 52-week high, no-chase, results blackout, ASM/GSM, F&O ban, red-flag filings, a business-quality check (no loss-making quarter, profit not down more than 25% YoY), a second-source price check, and portfolio caps (8 open positions, 2 per industry, 8 new entries per month).
4. **Suggests one stock** for the next session, or says **"No trade today"** and explains why.
5. **Gives a full plan:**
   - buy zone and no-chase price;
   - stop and its reason;
   - T1/T2 with backtested days-to-target;
   - position size;
   - what to do if it rises;
   - what to do if it falls: cause analysis and averaging rules;
   - the time exit.
6. **Shows every fact** with its date, source link and confidence score, on screen and in a PDF.
7. **Tracks every call as a paper trade:** fills, stops, targets, trailing stop, time exit and averaging alerts, so you can compare live results with the backtest.

Analysis from published rules and NSE data. Not investment advice, not SEBI-registered research. You make the final decision.

**Live copy:** https://trade-tracker-nse.onrender.com (password-protected; see [Login](#login)).

## Run it locally

```powershell
pip install -r requirements.txt
python -m tt.app
```

Open http://localhost:8000.

The first run downloads NSE history from January 2020: about 3,600 files plus corporate actions, which takes 30–60 minutes. You can start it from the app, or run it directly:

```powershell
python -m tt.data_sync
```

Then open **Strategy Lab → Run backtests**. The app picks the robust winner and uses it for the daily scans.

While the app runs, the daily scan starts by itself after **18:45 IST** on NSE trading days. **Update now** runs it any time.

**Missed evenings are caught up.** If the app was not running on a trading evening, the next start replays every missed session since `TT_TRACK_START` (23 Nov 2026), oldest first. Each replay sees only the NSE data up to that session, so it picks the same stock the live scan would have picked. Paper fills, stops and targets then follow the real prices. Replayed plans say "Caught up on …" in their history. Two inputs can differ from a live scan: NSE keeps no history of the ASM/GSM lists or FII/DII flows, so a replay uses today's ASM/GSM lists and leaves the flows out.

The local copy keeps everything in `data/` (SQLite, price cache, PDFs), so your paper-trade record survives restarts. Use the local copy for a lasting track record.

## Login

Set `TT_PASSWORD` and every page and API call asks for a password; **any username** works. Only `/healthz` stays open.

- **Locally:** put `TT_PASSWORD=...` in a `.env` file in the repo folder. It is git-ignored. Leave it unset for no login.
- **On Render:** see `TT_PASSWORD` under the service's **Environment** tab (click the eye icon).

## Deploy on Render (how the live copy is set up)

The live copy is a regular **free Web Service**. Render's *Blueprint* flow asks for a payment card, so it wasn't used; `render.yaml` documents the same settings for anyone who prefers it.

| Setting | Value |
|---|---|
| Repo / branch | `SandulaVinay/trade-tracker` / `rebuild/quant-trade-tracker` |
| Language | Python 3 |
| Build command | `pip install -r requirements.txt` |
| Start command | `python -m tt.app` (binds `0.0.0.0:$PORT`) |
| Instance type | Free ($0/month) |
| Health check path | `/healthz` |
| Env vars | `TT_PASSWORD` (Render **Generate**), `PYTHON_VERSION=3.12.10`, `TT_HISTORY_DAYS=560`, `TT_DATA_DIR=/tmp/tt-data` |

**On first start** the server:
- with a free database connected (next section), loads your saved trades, skips, watchlist and settings first, within seconds;
- loads 18 months of NSE history from `seed/history.zip`, which ships with the app, and downloads only the days after it;
- loads backtest results from `seed/backtests.json` (produced on full local history);
- rebuilds the paper-trade record by replaying every session since `TT_TRACK_START` (up to 60 sessions), then runs today's scan.

A progress bar on every screen shows the stage and the percentage done. The shares per stage are estimates (`_stage` in `tt/app.py`), so the speed varies. Without the database every session is replayed on each restart, one more per trading day; with it, only the sessions missed since the last save. If setup stops half way, it starts again by itself.

**Keep-awake.** Render sets `RENDER_EXTERNAL_URL`, and the server then pings its own `/healthz` every 10 minutes, so it does not sleep. Pages open at once and the 18:45 scan runs every evening. `TT_KEEPALIVE=0` turns this off.

**NSE access from Render works.** On 24 Nov 2026 all 760 history files and the corporate-actions API for 501 stocks downloaded with 0 errors. After logging in, `/api/nse-check` re-tests it.

**Free-tier limits:**
- **750 free instance hours per month, shared by every free service in the Render account.** Staying awake all month uses up to 744 of them. If another free service in the account (such as `ttd-1`) also runs for more than about 6 hours, Render suspends the free services until the next month.
- The disk is still wiped on every restart or deploy. Without the free database below, anything entered by hand on the live copy is lost: "I bought it", "I sold", skips, own trades, averaging, watchlist, capital and chat. The top bar then shows **Not backed up**.
- Full backtests need full history, so the server refuses to run them. Run them locally, then re-export the seed (see `HANDOFF.md`).
- PDFs are not kept across restarts; make them again from the trade.

### Keep your trades when the server restarts (free Neon database)

1. Sign up at [neon.com](https://neon.com) (free plan, no card) and create a project. Region: **AWS US East (Ohio)**, the same place as the Render server.
2. Press **Connect** in the project and copy the connection string (it starts with `postgresql://`). It contains a password: don't post it in a chat or commit it.
3. In Render, open the service, then **Environment**, and add `TT_DATABASE_URL` with that string as the value. Save and deploy.
4. In the app, open **Data & backups** at the bottom of any page. It should say **Saved in your own database**.

How it works (`tt/cloud.py`): SQLite stays the working database. Every change to a trade, skip, scan, watchlist entry, setting or chat message is noted and sent to Neon, before the page confirms it. On an empty disk everything is loaded back before any other work, and nothing is rebuilt while the saved trades can't be loaded. If two copies run at once, as in a deploy, the one that is behind is refused and loads the newer entries. Set the link on one server only. The app connects only when something changed, so the free database can sleep.

### Shares you already hold

**My trades → Add many at once** takes a list, one stock per line: `SYMBOL SHARES AVERAGE-PRICE`. Sending it again updates shares and averages. They show as **My own investments** on Today and My trades, and stay out of the app's own record and its 8 places (`tt/holdings.py`).

- Levels (stop, two targets) are measured from the close on the day you add the stock, with the strategy's formula. They are not backtested for stocks bought without its signal.
- Every evening each one gets an answer: hold, wait, weak, or may buy more. "May buy more" comes only on a day the strategy's own buy signal fires on it, once, and never above 10% of your capital.
- No averaging in a downtrend: `python scripts/study_averaging.py` shows why on NSE prices since 2021.
- Add the buy date at the end of a line (`ABC 10 250.50 2026-12-01`) to follow it as a normal trade from that day.
- A stock that is not on NSE needs today's price at the end of the line. It is recorded, without levels.

### Backups

With the database connected, the server backs up every trade, skip, scan, watchlist entry, chat message and setting by itself (`tt/backup.py`):

- **before an update:** when a newly pushed version starts, before it reads or changes anything;
- **weekly:** Friday 21:00 IST, after the evening scan, or as soon as the server is next up;
- **before a restore:** so a restore can be undone.

The newest 3 of each kind are kept in the database. The oldest is deleted only after a new one is stored and has been read back correctly. **Data & backups** lists them with **Download** and **Restore**, and can restore from a file. These backups live in the same Neon project as the data, so download one now and then, or run `python scripts/save_live_copy.py`: it asks for the site's password and saves a copy in `data/backups/` on your computer (newest 3 kept). That script also works on versions from before this feature.

`seed/history.zip` ages: each trading day adds two small downloads to a restart. Refresh it every few months on an up-to-date local copy with `python scripts/export_history.py`, then commit it.

## Screens

On a phone the five sections sit in a bottom bar; on a computer they are a menu on the left. A new visit always opens on Today. **Dark mode** is in the menu (and the footer on a phone); until you choose, it follows your device.

The charts are plain SVG drawn by `web/charts.js`: no chart library, no outside service, nothing to pay for. Point at a chart, or focus it and use the arrow keys, to read exact values. Gains and losses always carry a sign as well as a colour.

| Screen | What it does |
|---|---|
| Today | In order of importance: **what your shares are worth** now against what you paid, with a 3-month, 6-month or 1-year chart; **Do today** (anything to sell, book or buy, and which weak stocks not to average); four headline tiles; the **trade ticket** when there is a new pick; **Where each stock stands** (every open trade on one percent scale: room before the sell price, and distance to the targets; sort it, or switch between your shares and the app's paper trades); a money map, gain and loss by stock, the market, and money by industry. The ticket shows the price chart with its levels, the buy price, stop-loss, both targets, share count, the most you can lose, four steps for placing the order, and the checks the stock passed. It explains the pick: **Why this stock** (trend, the dip or breakout that triggered it, how it ranked against the other signals, and the strategy's tested record), **Strategy** (what it does, with the full rules folded away), **Past trades in this stock** (every earlier buy signal this stock gave under the same strategy since 2021, or since it had 200 sessions of history, traded with the same entry, stop, targets and exits, one position at a time: times bought, how many won and lost with the average gain and loss, best, worst, and the last 5 trades), and **Buy conditions**: every rule it passed, with the actual value, grouped as liquid uptrend, buy signal, market and portfolio, and company checks. Stock checks on the Stocks screen show the same conditions, so you can see which rules a stock misses. The chat's `today` answer and the PDF carry the same explanation. It has **Copy order details**, **I bought it** and **Skip this trade** buttons. **Skip this trade** asks why (pick a reason, add details). The app then follows the skipped plan with the same paper-trade rules: same buy zone, stop, targets, trailing and time exit, after charges. My trades shows each skip's "if taken" result, the trade details say whether skipping saved you a loss or cost you a profit, and Results has **Your skipped trades**: how many would have won or lost, the total, and a breakdown by your reason. In chat: `skip 12 because the price ran away` and `skipped`. The live check covers only the shares you really hold: *sell*, *book profit* or *hold* (see Live check below) |
| My trades | Every pick and what happened to it, with win/loss counts, P&L (booked and open, after charges), the running profit of the app's picks, the result of each trade and a date filter. Shares you held before have a card each: when to sell, and when to average. Tap a trade for its history and to log a sale, an add, or that you hold it with real money |
| Stocks | Check any NSE stock against the rules (buy / wait / avoid, with a chart of its levels), stocks close to a buy signal and your watchlist with small price charts, and stocks near a 52-week high |
| Results | Paper record against the 30-trade goal, what the backtest says to expect, ₹10 lakh in the strategy against the Nifty 500, falls from the peak, the return of every month, how single trades ended and why, every tested rule set by return and worst fall, and (folded away) the strategy comparison, **Run backtests** and every backtest trade |
| Ask | Chat: `analyse TCS`, `pdf today`, `holdings`, `bought 12 at 1450`, `ABDL now`, `ABDL 812`, `live`, `/` for commands |
| Data & backups | Linked from the menu, the NSE date at the top and the footer: sync log, rejected files and source tiers |

## Live check (market hours)

The live check answers "should I buy now?" once the market is open. It can't predict where the price goes next. It applies the plan's fixed rules to the current price, so the decision doesn't depend on nerves.

The card on Today lists only shares you hold with real money. For a new pick you have not bought, or a paper trade, ask in the chat with its price, for example `ABDL 812`.

| Situation | Answer |
|---|---|
| Before 9:15 (or market closed), not bought | **At the open:** buy at the open if it opens at or below the no-chase price; if it opens higher, place a limit buy at the top of the buy zone |
| Not bought, price at or below the top of the buy zone and above the stop | **Buy now**, with the share count recalculated at this price so the risk stays at 0.75% of capital |
| Not bought, price above the top of the buy zone | **Wait**: keep the limit buy at the top of the buy zone; don't raise it |
| Not bought, price at or below the stop, or the day's low touched it | **Skip**: the setup failed before you bought |
| Bought, price at or below the stop | **Sell** |
| Bought, price at or above an unbooked target | **Book profit**: sell a third (Target 1: then move the stop to your buy price) |
| Bought, otherwise | **Hold** |

Where it appears:
- **Today screen:** live prices feed **Do today**, the value of your shares and **Where each stock stands**, every 30 seconds while the market is open and the page is visible. **Check a price yourself** takes the price you see in your broker app.
- **Chat:** `ABDL now` (live price), `ABDL 812` or `should I buy ABDL at 812` (your price), `live` (everything).
- **Alerts:** **Turn on alerts** shows a browser notification when a row changes to buy, book profit, sell or skip. Alerts only work while the page is open.

**Price source.** The live price comes from NSE's quote API, best effort. On 14 Dec 2026 NSE refused it from the local machine (HTTP 403), so the live price may be missing. After a refusal the app waits 5 minutes before asking NSE again, and the card asks you to type the price instead. A typed price always works. When the market is closed, the card uses the last NSE close. `TT_LIVE_PROVIDER=off` turns NSE quotes off. A broker market-data feed (Angel One, Upstox, Dhan and others) would be more reliable; it is not built yet.

## Trust rules

- **Tier 1 (score 1.0):** NSE files and filings, SEBI, RBI, AMFI, NSE Indices, rating agencies. Only Tier 1 data sets prices and trade levels.
- **Tier 2 (0.8):** Reuters, Bloomberg, Business Standard, ET, Mint, BusinessLine, FE, Moneycontrol. Used for context only.
- **Tier 3/4:** aggregators, social media, Telegram, YouTube. These are dropped.
- **Score:** a fact scoring ≥ 0.85 is used. Between 0.60 and 0.85 it is marked *unverified* and not used for decisions. Below 0.60 it is discarded. An independent confirmation adds 0.1; a conflict subtracts 0.3; stale data subtracts 0.2.
- **Background facts:** an official filing older than the 7-day news window is still true, but it is marked *background* and not used for today's decision. The exception: a red-flag filing in the last 90 days still blocks a buy.
- **Asymmetric rule:** unverified bad news can block a buy, but unverified good news can never trigger one.
- **No pick on stale data:** if the latest trading day's NSE files are missing or fail the two-date check, you get "No pick today: fresh data not confirmed". The last verified scan is shown only for reference, clearly labelled.
- **Second-source price check:** the pick's close must match NSE's separate UDiFF file within 0.5%.
- **Splits and bonuses** come from NSE's corporate-actions feed, because bhavcopy `PREV_CLOSE` is *not* adjusted. A factor is applied only when the actual price move on the ex-date confirms it.

## Optional AI (free)

The chat works without any AI. To add plain-language summaries, set one of these, in the environment or in `.env`:

```powershell
$env:TT_LLM_PROVIDER="gemini"; $env:GEMINI_API_KEY="..."   # Google AI Studio free tier
```

```powershell
$env:TT_LLM_PROVIDER="groq";   $env:GROQ_API_KEY="..."     # Groq free tier
```

```powershell
$env:TT_LLM_PROVIDER="ollama"                              # local, fully free
```

The AI only rewrites the verified data it is given. Any answer that contains a number not present in that data is **rejected**.

## How the strategy is chosen

Every rule set in the catalog is backtested on NSE data. Signals start in January 2021, because they need 252 sessions of history.

**Backtest rules:**
- The signal fires at the close; the stock is bought at the next open, and skipped if it opens above the no-chase price.
- Stop at 2.5×ATR.
- Book ⅓ at T1 (1.5R) and ⅓ at T2 (3R), then trail the rest at 3×ATR.
- Time exit on day 45.
- At most 8 open positions, 2 per industry and 8 new entries per month (the live scan enforces the same caps).

**Costs and tax:**
- STT, stamp duty, exchange charges, SEBI fee, GST and DP charges.
- 0.10% slippage per side.
- 20% STCG per financial year.

A rule set qualifies only if it meets all of these:
- at least 30 trades;
- positive expectancy **in both** 2021–23 and 2024–now;
- positive returns with stops and trailing stops changed by ±20%.

Among the qualifiers, the app picks the one with the best **worst-period** return after costs and tax.

## What the backtest found (NSE data to 26 Nov 2026)

| | S3 pullback (active) | S3R pullback + beats Nifty | S2 breakout | S1 monthly momentum | Nifty 500 buy-and-hold |
|---|---|---|---|---|---|
| Trades | 291 | 298 | 325 | 302 | – |
| Win rate | 53% | 53% | 47% | 38% | – |
| Expectancy per trade | +2.9% | +2.5% | +1.0% | +1.8% | – |
| CAGR after costs and 20% STCG | 7.3% | 6.4% | 2.1% | 6.5% | 13.2% (price index) |
| CAGR, idle cash earning ~5% | 10.6% | 9.7% | 5.2% | 10.2% | – |
| Max drawdown | −22% | −22% | −23% | −23% | −19% |
| 2024–now CAGR | 3.6% | 2.3% | 4.2% | −1.6% | 7.6% |

**Relative strength did not help.** S3R adds "outperformed the Nifty 500 over both 3 and 6 months" to S3. It made every measure slightly worse, so S3 stays active.

**The monthly entry cap has a cost.** Capping new entries at 8 a month skips 8 S3 trades over 2021–2026. That lowers S3's CAGR from 7.8% to 7.3%, because the skipped trades were mostly dip-buys in busy months. The cap stays as a risk limit; raise `MAX_NEW_ENTRIES_PER_MONTH` in `tt/config.py` to trade every signal.

**The quality check is live only.** It is not part of the backtest: NSE offers no point-in-time history of quarterly results for 500 stocks back to 2020. Debt is not checked, because quarterly filings carry no balance sheet.

**Entry rules: don't wait for a dip.** `scripts/entry_study.py` replays S3 with different ways of buying on the day after the signal, using each day's open, high and low (`backtest.run(..., entry=..., entry_k=...)`). Limit orders below the price fill on the stocks that keep falling and miss the ones that bounce straight back:

| S3 entry rule (2021–2026) | Trades | Missed | Win rate | CAGR | 2024–now | Max drawdown |
|---|---|---|---|---|---|---|
| Buy at the open (the tested rule) | 291 | 0 | 53% | 7.5% | 3.9% | −22% |
| Limit at the top of the buy zone (close + 0.25 ATR) | 290 | 1 | 53% | 6.8% | 4.1% | −26% |
| Limit at the signal close | 301 | 63 | 53% | 7.7% | 4.8% | −23% |
| Limit 0.25 ATR below the close | 298 | 266 | 47% | 8.0% | 5.9% | −20% |
| Limit 0.5 ATR below the close | 306 | 725 | 43% | 8.0% | 0.8% | −19% |
| Limit 1 ATR below the close | 297 | 3,182 | 35% | 6.9% | −1.7% | −15% |
| Wait for a dip of 0.5 ATR after the open | 290 | 553 | 44% | 7.9% | 0.8% | −14% |
| Wait for a dip of 1 ATR after the open | 282 | 2,683 | 33% | 3.1% | 0.8% | −16% |

"Missed" counts signals whose limit never filled (a missed slot is often refilled by the next signal, so trade counts stay similar). No dip rule beat buying at the open in both periods and under the ±20% stop test, so the live check says buy when the price is inside the buy zone, and doesn't wait for lower. Intraday fills are checked against the stop on the same day, and targets count from the next session. These are daily bars: rules like "wait 15 minutes after the open" can't be tested.

**No rule set beat simply holding the Nifty 500** over 2021–2026 after costs and tax. That matches the research plan: keep most money in an index core and run this as a small, rule-based satellite. The app shows this comparison in the Strategy Lab.

## Configuration

All thresholds live in `tt/config.py`. The main defaults:
- capital ₹5,00,000;
- risk 0.75% of capital per trade, max 10% of capital in one stock;
- max 8 open positions;
- regime PARTIAL halves the position size.

Environment variables:

| Variable | Purpose |
|---|---|
| `TT_PASSWORD` | Enables login (any username) |
| `TT_DATABASE_URL` | Postgres link that keeps your entries when the disk is wiped (see Deploy) |
| `TT_DATA_DIR` | Where the SQLite database, price cache and PDFs live (default `data/`) |
| `TT_HISTORY_DAYS` | Keep only this many days of history (cloud); `0` means full history from 2020 |
| `PORT`, `TT_HOST` | Server port and host (binds `0.0.0.0` when `PORT` is set) |
| `TT_NO_SCHEDULER` | Turn off the background daily scan and the first-start download (used by tests) |
| `TT_TRACK_START` | First session of the paper-trade record; missed sessions from here on are replayed (default `2026-11-23`) |
| `TT_CATCHUP_SESSIONS` | Most sessions replayed in one catch-up (default 60) |
| `TT_LIVE_PROVIDER` | Live price source for the live check: `nse` (default, best effort) or `off` (typed prices only) |
| `TT_KEEPALIVE` | `0` stops the Render server pinging itself to stay awake (default on when `RENDER_EXTERNAL_URL` is set) |
| `TT_LLM_PROVIDER`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TT_OLLAMA_URL`, `TT_OLLAMA_MODEL` | Optional AI |

## Project layout

```
tt/         backend (FastAPI app, NSE client, sync, market panel, strategies, backtest,
            signals, trade plan, tracker, company checks, confidence scoring, PDF, chat, LLM)
web/        single-page frontend (vanilla JS, no build step): app.js (screens), charts.js (SVG charts), style.css
tests/      test_core.py (calculations), test_api.py (offline end-to-end API/tracker), test_cloud.py (wiped disk, saving)
seed/       backtests.json: backtest results from full local history, loaded on fresh servers
            index_history.json: official Nifty 500 closes since 2021, for the strategy-or-index chart
scripts/    save_live_copy.py: save the live site's trades and skips on this computer
            export_history.py: refresh seed/history.zip (price history for fast restarts)
            export_seed.py: re-export the seed files after running backtests locally
            entry_study.py: compare entry rules (buy at the open vs limit orders vs dips)
render.yaml documented Render settings
HANDOFF.md  project status, decisions, open items and next steps
```

## Known limits

- History starts in January 2020 (NSE's delivery-data file format). There is no 2008-type crash in the sample.
- The backtest universe is today's Nifty 500 (survivorship bias, which makes results look better).
- The benchmark is the Nifty 500 price index, without dividends.
- Demergers (e.g. Siemens, Vedanta) are not price-adjusted, because NSE publishes no ratio for them.
- The averaging rule and the F&O open-interest context come from the research plan and are **not backtested**.
- Quarterly results come from NSE integrated filings (XBRL). Banks and some companies may show "data missing".

## Tests

```powershell
python -m pytest -q
```

111 tests: core calculations (charges, tax, trade-plan levels, expiry, confidence, corporate actions, price cross-check, password gate, synthetic backtest, relative strength, quality check, portfolio caps, live-trade target booking, averaging guard, live check, entry rules, pick explanation, per-stock record, skip reasons and what-if, holdings, chart numbers) and offline end-to-end API and tracker flows, including the catch-up of missed sessions. The tests never touch the network or the real database.
