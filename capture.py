"""Save the game's raw packets, and play them back as if the game were running.

    python3 capture.py record               drive, then press Ctrl-C
    python3 capture.py play captures/X.gz   with server.py running

Stop server.py while recording, because only one program can listen to the game.
"""

import argparse
import gzip
import signal
import socket
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from f1telemetry import capture_file, packets
from f1telemetry.receiver import BUFFER_BYTES, FORMAT

CAPTURE_DIR = Path(__file__).resolve().parent / "captures"
PACKET_TYPES = [
    "Motion", "Session", "LapData", "Event", "Participants", "CarSetups",
    "CarTelemetry", "CarStatus", "FinalClassification", "LobbyInfo", "CarDamage",
    "SessionHistory", "TyreSets", "MotionEx", "TimeTrial", "LapPositions",
]


def type_name(data):
    if len(data) < packets.HEADER_SIZE:
        return "too short"
    pid = packets.decode_header(data).packet_id
    return PACKET_TYPES[pid] if pid < len(PACKET_TYPES) else f"type {pid}"


class Recording:
    """A capture in progress. The file appears with the first packet."""

    def __init__(self, folder):
        self.folder = folder
        self.path = self.writer = None
        self.counts = Counter()
        self.warned = False

    def add(self, data):
        now = time.monotonic()
        if self.writer is None:
            self.folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            self.path = self.folder / f"capture_{stamp}.gz"
            self.writer, self.start, self.flushed = \
                capture_file.CaptureWriter(self.path), now, now
        self.writer.add(now - self.start, data)
        self.counts[type_name(data)] += 1
        self.check_format(data)
        if now - self.flushed >= 1:
            self.writer.flush()
            self.flushed = now
            print(f"{self.writer.count:,} packets, {now - self.start:.0f} seconds",
                  end="\r", flush=True)

    def check_format(self, data):
        """Say so at once, not after a whole drive the app cannot use."""
        if self.warned or len(data) < packets.HEADER_SIZE:
            return
        sent = packets.decode_header(data).packet_format
        if sent != FORMAT:
            self.warned = True
            print(f"\nThe app cannot use this: game is sending the {sent} format, "
                  f"set UDP Format to {FORMAT}", flush=True)

    def finish(self):
        if self.writer is None:
            print("No packets arrived. Check the game's UDP settings, and that you are on track.")
            return
        self.writer.close()
        print(f"\nSaved {self.writer.count:,} packets to {self.path}")
        print("  " + ", ".join(f"{name} {n}" for name, n in self.counts.most_common()))


def record(port, folder):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, BUFFER_BYTES)
    try:
        sock.bind(("0.0.0.0", port))
    except OSError:
        sys.exit(f"Port {port} is busy. If the dashboard is running, stop server.py first.")

    signal.signal(signal.SIGTERM, signal.default_int_handler)   # stop like Ctrl-C does
    recording = Recording(folder)
    print(f"listening on port {port}, press Ctrl-C to stop", flush=True)
    try:
        while True:
            recording.add(sock.recv(2048))
    except KeyboardInterrupt:
        pass
    sock.setblocking(False)
    try:
        while True:                 # whatever had already arrived
            recording.add(sock.recv(2048))
    except BlockingIOError:
        pass
    recording.finish()


def play(path, port, speed):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            print(f"playing {path.name} to port {port}", flush=True)
            count = capture_file.play(
                path, lambda data: sock.sendto(data, ("127.0.0.1", port)), speed)
        except FileNotFoundError:
            sys.exit(f"No such file: {path}")
        except gzip.BadGzipFile:
            sys.exit(f"{path} is not a capture file")
    print(f"done, {count:,} packets")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)
    r = commands.add_parser("record", help="save the game's packets")
    r.add_argument("--port", type=int, default=20777, help="must match the game")
    r.add_argument("--out-dir", type=Path, default=CAPTURE_DIR)
    b = commands.add_parser("play", help="play a capture to server.py")
    b.add_argument("file", type=Path)
    b.add_argument("--port", type=int, default=20777)
    b.add_argument("--speed", type=float, default=1.0, help="2 is twice as fast")
    a = p.parse_args()
    if a.command == "record":
        record(a.port, a.out_dir)
    elif a.speed <= 0:
        p.error("--speed must be more than 0")
    else:
        try:
            play(a.file, a.port, a.speed)
        except KeyboardInterrupt:
            print("\nstopped")


if __name__ == "__main__":
    main()
