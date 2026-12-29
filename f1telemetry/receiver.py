"""Receives the game's UDP packets."""

import socket
import threading
import time

BUFFER_BYTES = 4 * 1024 * 1024     # room for a few seconds if we fall behind


class Receiver(threading.Thread):
    """Hands every packet to `on_packet(data, arrival)` on its own thread."""

    def __init__(self, port, on_packet):
        super().__init__(daemon=True, name="receiver")
        self._on_packet = on_packet
        self._stopping = threading.Event()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, BUFFER_BYTES)
        self._socket.settimeout(0.25)
        self._socket.bind(("0.0.0.0", port))

    def run(self):
        while not self._stopping.is_set():
            try:
                data = self._socket.recv(2048)
            except socket.timeout:
                continue
            self._on_packet(data, time.monotonic())
        self._socket.close()

    def stop(self):
        self._stopping.set()
        self.join()
