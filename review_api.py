"""Review API: read saved session logs and summarize them per lap.

Serves the review page (static/review.html) with JSON derived from the
Parquet files logger.py writes:

    GET /api/sessions              -> list of saved/in-progress session files
    GET /api/laps?file=<name>      -> per-lap summaries for the player
    GET /api/lapdata?file=&lap=N   -> per-frame traces + lockup zones for a lap
"""

import glob
import json
import os
import re
from http.server import SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import pandas as pd

from f1telemetry.analysis import laps

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")

# Only these filenames are ever opened — no path traversal.
SAFE_NAME = re.compile(r"^(saved|session)_[0-9_]+\.parquet$")


def list_sessions():
    files = sorted(
        glob.glob(os.path.join(LOG_DIR, "saved_*.parquet"))
        + glob.glob(os.path.join(LOG_DIR, "session_*.parquet")),
        key=os.path.getmtime, reverse=True)
    out = []
    for f in files:
        out.append({
            "file": os.path.basename(f),
            "saved": os.path.basename(f).startswith("saved_"),
            "mtime": os.path.getmtime(f),
            "sizeKB": round(os.path.getsize(f) / 1024),
        })
    return out


def _load_player(fname):
    if not SAFE_NAME.match(fname):
        raise ValueError("bad filename")
    path = os.path.join(LOG_DIR, fname)
    df = pd.read_parquet(path)
    df = df[df["isPlayer"] == True].copy()          # noqa: E712
    df = df.sort_values("sessionTime").reset_index(drop=True)
    return df


class ReviewHandler(SimpleHTTPRequestHandler):
    """Static files + /api/* JSON endpoints."""

    def do_GET(self):
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            return super().do_GET()
        try:
            q = parse_qs(parsed.query)
            if parsed.path == "/api/sessions":
                body = list_sessions()
            elif parsed.path == "/api/laps":
                body = laps.lap_summaries(_load_player(q["file"][0]))
            elif parsed.path == "/api/lapdata":
                body = laps.lap_traces(_load_player(q["file"][0]), int(q["lap"][0]))
            else:
                self.send_error(404)
                return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (KeyError, ValueError, IndexError) as e:
            self.send_error(400, str(e))
        except FileNotFoundError:
            self.send_error(404, "session file not found")

    def log_message(self, *args):
        pass  # keep the console quiet
