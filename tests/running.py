"""Start the real app as its own process, on spare ports, for tests."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parent.parent


def spare_ports():
    """One UDP and two TCP port numbers nothing is using."""
    socks = [socket.socket(socket.AF_INET, kind) for kind in
             (socket.SOCK_DGRAM, socket.SOCK_STREAM, socket.SOCK_STREAM)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = tuple(s.getsockname()[1] for s in socks)
    for s in socks:
        s.close()
    return ports


def wait_until(check, seconds=15, what="condition"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def send(port, moments, pause=0.002):
    """Send packets as the game would."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for moment in moments:
            for data in moment:
                s.sendto(data, ("127.0.0.1", port))
            time.sleep(pause)


class App:
    def __init__(self, log_dir, ports=None, script="server.py", args=(), env=None):
        self.udp, self.ws, self.http = ports or spare_ports()
        self.log_dir = Path(log_dir)
        options = ["--ws-port", self.ws, "--http-port", self.http]
        if script == "server.py":
            options += ["--udp-port", self.udp, "--log-dir", self.log_dir]
        self.out = open(self.log_dir / f"{script}-{time.monotonic_ns()}.log", "w+")
        self.process = subprocess.Popen(
            [sys.executable, "-u", script, *map(str, [*options, *args])], cwd=ROOT,
            stdout=self.out, stderr=subprocess.STDOUT, env={**os.environ, **(env or {})})

    @property
    def ports(self):
        return self.udp, self.ws, self.http

    def output(self):
        self.out.flush()
        return Path(self.out.name).read_text()

    def wait_ready(self):
        def ready():
            assert self.process.poll() is None, self.output()
            try:
                for port in (self.ws, self.http):
                    socket.create_connection(("127.0.0.1", port), 0.5).close()
                return True
            except OSError:
                return False
        wait_until(ready, what="the app to start")
        return self

    def send(self, moments, pause=0.002):
        send(self.udp, moments, pause)

    def talk(self, *commands, until=lambda m: True, seconds=15):
        """Send dashboard commands, then return the first message that matches."""
        async def go():
            async with websockets.connect(f"ws://127.0.0.1:{self.ws}") as w:
                for c in commands:
                    await w.send(json.dumps(c))
                while True:
                    m = json.loads(await w.recv())
                    if until(m):
                        return m
        return asyncio.run(asyncio.wait_for(go(), seconds))

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.http}{path}", timeout=10) as r:
            body = r.read()
            return json.loads(body) if path.startswith("/api/") else body.decode()

    def stop(self, sig=signal.SIGTERM):
        if self.process.poll() is None:
            self.process.send_signal(sig)
        try:
            return self.process.wait(20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise

    def __enter__(self):
        return self.wait_ready()

    def __exit__(self, *_):
        self.stop()
        self.out.close()
