"""Receives the game's UDP packets and groups them into frames."""

import socket
import struct
import threading
import time
import traceback
from dataclasses import dataclass

from . import packets
from .analysis.laps import compute_lockups

FORMAT = 2025
LATE_FRAMES = 30                    # further back than this is a rewind, not lateness
BUFFER_BYTES = 4 * 1024 * 1024      # room for a few seconds if we fall behind
QUIET_SECONDS = 0.25


@dataclass
class Frame:
    """Every car's values at one moment of the game."""
    session_uid: int
    game_time: float
    frame_id: int               # goes back on a flashback
    overall_frame_id: int
    arrival: float              # time.monotonic() of the first packet
    player_idx: int
    cars: list                  # one dict per car
    session: dict

    @property
    def player(self):
        return self.cars[self.player_idx]


class FrameBuilder:
    """Collects packets until the game moves on to the next frame, then passes the
    finished frame on. Values the game sends less often carry over."""

    def __init__(self, on_frame):
        self._on_frame = on_frame
        self._header = None         # of the frame being collected
        self._arrival = 0.0
        self._has_lap = False
        self._clear()
        self.late_packets = 0
        self.wrong_format = None    # the format the game is sending, if not 2025

    def _clear(self):
        self._cars = [{} for _ in range(packets.NUM_CARS)]
        self._session = {}

    def feed(self, data, arrival):
        try:
            header = packets.decode_header(data)
            if header.packet_format != FORMAT:
                self.wrong_format = header.packet_format
                return
            self.wrong_format = None
            packet = packets.decode(data)
        except struct.error:
            return  # cut short
        if packet is None or header.player_idx >= packets.NUM_CARS:
            return

        if not self._start_or_continue(header, arrival):
            self.late_packets += 1
            return
        if packet.cars:
            for car, new in zip(self._cars, packet.cars):
                car.update(new)
            self._has_lap |= header.packet_id == packets.PID_LAP_DATA
        elif packet.player:
            self._cars[header.player_idx].update(packet.player)
        else:
            self._session = packet.session

    def _start_or_continue(self, header, arrival):
        """Finish the current frame if this packet belongs to another one. False
        means the packet is late and should be ignored."""
        now = self._header
        if now is not None and header.session_uid == now.session_uid:
            behind = now.overall_frame - header.overall_frame
            if behind == 0:
                return True
            if 0 < behind <= LATE_FRAMES:
                return False
        self.flush()
        if now is not None and header.session_uid != now.session_uid:
            self._clear()
        self._header, self._arrival = header, arrival
        return True

    def flush(self):
        """Finish the current frame now, without waiting for the next one."""
        if not self._has_lap:
            return
        self._has_lap = False
        h = self._header
        player = self._cars[h.player_idx]
        if "wheelSlipRatio" in player:
            player["lockups"] = compute_lockups(
                player["wheelSlipRatio"], player.get("brake", 0.0))
        self._on_frame(Frame(
            h.session_uid, h.session_time, h.frame, h.overall_frame, self._arrival,
            h.player_idx, [dict(car) for car in self._cars], self._session))


class Receiver(threading.Thread):
    """Feeds a FrameBuilder from the network, on its own thread."""

    def __init__(self, builder, port):
        super().__init__(daemon=True, name="receiver")
        self._builder = builder
        self._stopping = threading.Event()
        self._errors = set()        # already printed
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, BUFFER_BYTES)
        self._socket.settimeout(QUIET_SECONDS)
        self._socket.bind(("0.0.0.0", port))

    def run(self):
        while not self._stopping.is_set():
            try:
                data = self._socket.recv(2048)
            except socket.timeout:
                self._try(self._builder.flush)  # nothing is coming to finish the last frame
                continue
            self._try(self._builder.feed, data, time.monotonic())
        self._try(self._builder.flush)
        self._socket.close()

    def _try(self, action, *args):
        """One bad packet must not end the thread, or the rest of the race is lost."""
        try:
            action(*args)
        except Exception as e:
            if repr(e) not in self._errors and len(self._errors) < 20:
                self._errors.add(repr(e))
                traceback.print_exc()

    def stop(self):
        self._stopping.set()
        self.join()
