"""Save a copy of the live site's trades, skips, watchlist, scans and chat on this computer. It only reads.

    python scripts/save_live_copy.py            (add --window to paste the password into a small window)

Asks for the site's password (typed here, not stored or shown). Writes data/backups/live-<date>.json and keeps the
newest 3. Put it back in the app under Data & sources -> Restore from a file.
Works with the older version of the site too, which has no backup page.
"""
import argparse
import getpass
import json
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tt import backup, config  # noqa: E402

SITE = "https://trade-tracker-nse.onrender.com"


def from_older_site(get) -> dict:
    """Build the backup from the pages an older version has."""
    calls, events = [], []
    for c in get("/api/calls"):
        full = get(f"/api/calls/{c['id']}")
        events += full.pop("events")
        full.pop("average_ok", None)
        for k in ("plan", "whatif"):
            if full.get(k) is not None:
                full[k] = json.dumps(full[k])
        calls.append(full)
    scans = []
    newest = get("/api/today")
    newest.pop("last_scan", None)
    for i, s in enumerate(get("/api/scans?limit=100000")):
        # older scans come without their details: enough to know the day was done, so it is not replayed
        result = newest if i == 0 and newest.get("status") == s["status"] else {"status": s["status"], "message": s["message"]}
        scans.append({**{k: s[k] for k in ("id", "data_date", "run_at", "status")}, "result": json.dumps(result)})
    watch = [{k: w.get(k) for k in ("symbol", "added_at", "kind", "note")} for w in get("/api/watchlist")["manual"]]
    capital = get("/api/status")["capital"]
    return backup.document({"calls": calls, "call_events": events, "scans": scans, "watchlist": watch,
                            "chat": get("/api/chat?limit=100000"),
                            "kv": [{"key": "capital", "value": json.dumps(capital), "updated_at": None}]})


def ask_in_window(site: str, why: str = "used once to read your trades, never stored", button: str = "Save a copy") -> str:
    """Terminals often refuse Ctrl+V for hidden text; a normal text box does not."""
    import tkinter as tk
    root, out = tk.Tk(), []
    root.title(f"Trade Tracker: {button.lower()}")
    root.attributes("-topmost", True)
    tk.Label(root, text=f"Password for {site}\n({why})", padx=20, pady=12).pack()
    box = tk.Entry(root, show="*", width=42)
    box.pack(padx=20)
    show = tk.BooleanVar()
    tk.Checkbutton(root, text="Show what I typed", variable=show,
                   command=lambda: box.config(show="" if show.get() else "*")).pack(pady=4)

    def done(*_):
        out.append(box.get().strip())
        root.destroy()
    tk.Button(root, text=button, command=done, width=max(16, len(button) + 2)).pack(pady=(4, 14))
    root.bind("<Return>", done)
    root.after(200, box.focus_force)
    root.mainloop()
    if not out or not out[0]:
        sys.exit("No password given. Nothing was saved.")
    return out[0]


def main() -> None:
    ap = argparse.ArgumentParser(description="Save a copy of the live site's entries on this computer.")
    ap.add_argument("--site", default=SITE)
    ap.add_argument("--window", action="store_true", help="ask for the password in a small window")
    args = ap.parse_args()
    site = args.site.rstrip("/")
    web = requests.Session()
    web.auth = ("me", ask_in_window(site) if args.window else getpass.getpass(f"Password for {site}: "))

    save(web, site)


def save(web: requests.Session, site: str) -> dict:
    """Write the copy and return it."""
    def get(path):
        r = web.get(site + path, timeout=90)
        if r.status_code == 401:
            sys.exit("The site refused that password. Nothing was saved.")
        r.raise_for_status()
        return r.json()

    job = get("/api/status")["job"]
    if job.get("name") and not job.get("finished"):
        print("Note: the site is still updating, so this copy may be incomplete. Run it again when the update is done.")
    r = web.get(site + "/api/backups/current", timeout=90)
    doc = backup.check(r.json() if r.ok else from_older_site(get))

    folder = config.DATA_DIR / "backups"
    folder.mkdir(exist_ok=True)
    path = folder / f"live-{doc['made_at'][:19].replace(':', '').replace('T', '-')}.json"
    path.write_text(json.dumps(doc), encoding="utf8")
    backup.check(json.loads(path.read_text(encoding="utf8")))   # readable before an old one goes
    for old in sorted(folder.glob("live-*.json"))[:-backup.KEEP]:
        old.unlink()
    n = backup.counts(doc)
    print(f"Saved {n['trades']} trades ({n['skips']} skipped by you), {n['watchlist']} watchlist stocks and {n['scans']} scans")
    print("Trades:", ", ".join(f"{c['symbol']} ({c['status']})" for c in doc["tables"]["calls"]) or "none")
    print("File:", path)
    return doc


if __name__ == "__main__":
    main()
