"""Play a recorded session back through the dashboard.

    python3 replay.py                          the most recent session
    python3 replay.py logs/saved_X.parquet     a specific one

Then open http://localhost:8000.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from f1telemetry import playback, startup
from f1telemetry.recordings import LOG_DIR, list_recordings


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", nargs="?", type=Path)
    p.add_argument("--ws-port", type=int, default=8765)
    p.add_argument("--http-port", type=int, default=8000)
    a = p.parse_args()
    path = a.file
    if path is None:
        found = list_recordings(LOG_DIR)
        if not found:
            sys.exit("No recorded sessions in logs/. Drive a session first.")
        path = LOG_DIR / found[0]["file"]
    if not path.exists():
        sys.exit(f"No such file: {path}")
    try:
        startup.take_over(None, [a.ws_port, a.http_port])
    except startup.PortInUse as e:
        sys.exit(f"[init]  {e}")
    asyncio.run(playback.run(path.resolve(), a.ws_port, a.http_port))


if __name__ == "__main__":
    main()
