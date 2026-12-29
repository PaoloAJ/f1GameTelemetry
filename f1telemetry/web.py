"""Serves the pages in static/ and the lap review data.

    /api/sessions               recorded sessions, newest first
    /api/laps?file=NAME         one entry per lap
    /api/lapdata?file=&lap=N    what the charts draw for one lap
"""

import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import recordings
from .analysis import laps

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, log_dir, **kwargs):
        self.log_dir = log_dir
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def do_GET(self):
        url = urlparse(self.path)
        if not url.path.startswith("/api/"):
            return super().do_GET()
        try:
            body = self._answer(url.path, parse_qs(url.query))
        except FileNotFoundError:
            return self.send_error(404, "session file not found")
        except recordings.UnreadableRecording:
            return self.send_error(422, "session file is damaged")
        except (KeyError, ValueError) as e:
            return self.send_error(400, str(e))
        if body is NotImplemented:
            return self.send_error(404)
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _answer(self, path, query):
        if path == "/api/sessions":
            return recordings.list_recordings(self.log_dir)
        if path not in ("/api/laps", "/api/lapdata"):
            return NotImplemented
        player = recordings.load_player(
            recordings.resolve(query["file"][0], self.log_dir), laps.COLUMNS)
        if path == "/api/laps":
            return laps.lap_summaries(player)
        return laps.lap_traces(player, int(query["lap"][0]))

    def log_message(self, *args):
        pass  # keep the console quiet


class Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(port, log_dir):
    """Start serving in the background."""
    server = Server(("0.0.0.0", port), partial(Handler, log_dir=log_dir))
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    print(f"[web]   dashboard at http://localhost:{port}")
    print(f"[web]   lap review at http://localhost:{port}/review.html")
    return server
