"""Live F1 25 dashboard and recorder.

    python3 server.py            then open http://localhost:8000
    LOG=0 python3 server.py      dashboard only, nothing is recorded
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from f1telemetry import app, startup
from f1telemetry.recordings import LOG_DIR


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--udp-port", type=int, default=20777, help="must match the game")
    p.add_argument("--ws-port", type=int, default=8765)
    p.add_argument("--http-port", type=int, default=8000)
    p.add_argument("--log-dir", type=Path, default=LOG_DIR)
    a = p.parse_args()
    try:
        startup.take_over(a.udp_port, [a.ws_port, a.http_port])
    except startup.PortInUse as e:
        sys.exit(f"[init]  {e}")
    asyncio.run(app.run(a.udp_port, a.ws_port, a.http_port, a.log_dir.resolve(),
                        record=os.environ.get("LOG", "1") != "0"))


if __name__ == "__main__":
    main()
