"""Raw packets on disk, exactly as the game sent them.

A gzip file. Each packet is its arrival time in seconds since the first one, its
length, then its bytes.
"""

import gzip
import struct
import time
import zlib

_HEAD = struct.Struct("<dH")


class CaptureWriter:
    def __init__(self, path):
        self.count = 0
        self._file = gzip.open(path, "wb", compresslevel=6)

    def add(self, seconds, data):
        self._file.write(_HEAD.pack(seconds, len(data)) + data)
        self.count += 1

    def flush(self):
        """Get everything so far onto the disk, in case we are killed."""
        self._file.flush()

    def close(self):
        self._file.close()


def write_packets(path, packets):
    """Save (seconds, bytes) pairs. Returns how many."""
    out = CaptureWriter(path)
    for seconds, data in packets:
        out.add(seconds, data)
    out.close()
    return out.count


def read_packets(path):
    """Yield (seconds, bytes) pairs. A file that was cut off gives everything up to
    the cut. Raises gzip.BadGzipFile if it is not a capture."""
    with gzip.open(path, "rb") as f:
        while True:
            try:
                head = f.read(_HEAD.size)
                if len(head) < _HEAD.size:
                    return
                seconds, length = _HEAD.unpack(head)
                data = f.read(length)
            except (EOFError, zlib.error):
                return
            if len(data) < length:
                return
            yield seconds, data


def play(path, send, speed=1.0, sleep=time.sleep):
    """Call `send(data)` for each packet at the pace it was recorded. Returns how
    many were sent."""
    start, count = time.monotonic(), 0
    for seconds, data in read_packets(path):
        wait = start + seconds / speed - time.monotonic()
        if wait > 0:
            sleep(wait)
        send(data)
        count += 1
    return count
