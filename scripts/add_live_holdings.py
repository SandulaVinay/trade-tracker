"""Send your own list of shares to the live site (the same as My trades -> Add many at once).

    python scripts/add_live_holdings.py --window

Reads data/holdings.txt, one stock per line: SYMBOL SHARES AVERAGE-PRICE. Asks for the site's password (not stored or
shown) and saves a copy of the site on this computer first. Sending the list again updates shares and averages; it
never adds a stock twice and never removes one.
"""
import argparse
import getpass
import json
import sys
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from save_live_copy import SITE, ask_in_window, save  # noqa: E402
from tt import config  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf8")
    ap = argparse.ArgumentParser(description="Send data/holdings.txt to the live site.")
    ap.add_argument("--site", default=SITE)
    ap.add_argument("--window", action="store_true", help="ask for the password in a small window")
    ap.add_argument("--anyway", action="store_true", help="add even if trades from your last copy are missing on the site")
    args = ap.parse_args()
    site = args.site.rstrip("/")
    text = (config.DATA_DIR / "holdings.txt").read_text(encoding="utf8")
    web = requests.Session()
    # a pause can outlast the server's idle connection; only reads are repeated, never the list itself
    again = HTTPAdapter(max_retries=Retry(total=4, backoff_factor=1, status_forcelist=(502, 503, 504), allowed_methods=("GET",),
                                          raise_on_status=False))
    web.mount("https://", again)
    web.mount("http://", again)
    web.auth = ("me", ask_in_window(site, "used once to add your list, never stored", "Add my shares") if args.window else getpass.getpass(f"Password for {site}: "))

    def call(method: str, path: str, **kw):
        r = web.request(method, site + path, timeout=180, **kw)
        if r.status_code == 401:
            sys.exit("The site refused that password. Nothing was added.")
        if not r.ok:
            try:
                why = r.json()["detail"]
            except (ValueError, KeyError):
                why = f"error {r.status_code}"
            sys.exit(f"Not added: {why}")
        return r.json()

    s = call("GET", "/api/status")
    print("Saving to the database:", {k: s.get("saving", {}).get(k) for k in ("enabled", "ready", "pending", "error")})
    copies = sorted((config.DATA_DIR / "backups").glob("live-*.json"))
    before = json.loads(copies[-1].read_text(encoding="utf8"))["tables"]["calls"] if copies else []
    there = {c["symbol"] for c in save(web, site)["tables"]["calls"]}
    gone = sorted({c["symbol"] for c in before} - there)
    if gone and not args.anyway:    # a restore done later would replace everything, this list included
        sys.exit(f"Nothing added. Trades in your last copy ({copies[-1].name}) are not on the site: {', '.join(gone)}. "
                 "Restore that copy first under Data & sources, or run this with --anyway.")
    for x in call("POST", "/api/holdings", json={"text": text})["items"]:
        print(f"  {x['symbol']}: {x['status']}")
    home: dict = {}
    for _ in range(20):      # the first check of each runs on the server in the background
        time.sleep(3)
        home = call("GET", "/api/home")
        if all(h["check"] or h["no_data"] for h in home["holdings"]):
            break
    for h in home["holdings"] + [p for p in home["positions"] if p["mode"] == "live"]:
        print(f"{h['symbol']}: {h['qty_open']} at {h['entry_price']}, now {h['last_price']}; {h['steps'][0]['title'] if h['steps'] else '-'}; "
              f"stop {h['stop']}, targets {h['target1']} and {h['target2']}")
    print("Saving to the database:", {k: call("GET", "/api/status").get("saving", {}).get(k) for k in ("ready", "pending", "error")})


if __name__ == "__main__":
    main()
