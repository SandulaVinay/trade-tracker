"""Pack the last 560 days of verified NSE data into seed/history.zip, so a wiped cloud server starts from it
and downloads only the newer days. Run every few months on a copy that is up to date:

    python scripts/export_history.py

The older the file, the more days a restarted server has to download (two small files per trading day).
"""
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tt import history, store  # noqa: E402

if __name__ == "__main__":
    start = (store.now_ist().date() - timedelta(days=560)).isoformat()
    info = history.export(history.PATH, start)
    print(info, f"{history.PATH.stat().st_size / 1e6:.1f} MB")
