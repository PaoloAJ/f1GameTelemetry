"""Connects the parts: game packets in, dashboard and recordings out."""

import asyncio
import signal
import struct
import threading
import time

from . import packets, web
from .analysis.laps import compute_lockups
from .live import LiveFeed, LiveState
from .receiver import Receiver

IDLE_SECONDS = 8            # no movement for this long ends a session


class _Cars:
    """Latest values for all 22 cars, which is what gets recorded."""

    def __init__(self):
        self.cars = [{} for _ in range(packets.NUM_CARS)]
        self.session = {}
        self.player_idx = 0


class App:
    def __init__(self, log_dir, record):
        self.state = LiveState()
        self.cars = _Cars()
        self.logger = None
        self.logging = threading.Lock()     # packets and saves come from two threads
        if record:
            from logger import SessionLogger
            self.logger = SessionLogger(str(log_dir))

    def on_packet(self, data, arrival):
        try:
            packet = packets.decode(data)
        except struct.error:
            return  # cut short
        if packet is None or packet.header.player_idx >= packets.NUM_CARS:
            return
        player = self.cars.player_idx = packet.header.player_idx

        if packet.cars:
            for car, new in zip(self.cars.cars, packet.cars):
                car.update(new)
            self.state.update(packet.cars[player])
        elif packet.player:
            brake = self.cars.cars[player].get("brake", 0.0)
            new = {**packet.player,
                   "lockups": compute_lockups(packet.player["wheelSlipRatio"], brake)}
            self.cars.cars[player].update(new)
            self.state.update(new)
        elif packet.session:
            self.cars.session = packet.session
            self.state.update({}, packet.session)

        # The lap packet carries lap number and distance, so record on that one.
        if packet.header.packet_id == packets.PID_LAP_DATA and self.logger:
            with self.logging:
                self.logger.on_frame(self.cars)

    def save(self, reason):
        if not self.logger:
            return
        with self.logging:
            result = self.logger.finalize_session(reason=reason)
        if result:
            self.state.set(savedNotice={**result, "at": time.time()})
            self.state.reset_sectors()

    def on_command(self, command):
        if command.get("cmd") == "save":
            self.save("manual")

    async def save_when_idle(self):
        """Save once the car has been still for a while."""
        last, since, moved = None, time.monotonic(), False
        while True:
            await asyncio.sleep(0.25)
            distance = self.state.snapshot()["totalDistance"]
            if distance != last:
                moved = last is not None
                last, since = distance, time.monotonic()
            elif moved and time.monotonic() - since > IDLE_SECONDS:
                self.save("auto")
                moved = False


async def until_stopped(*jobs):
    """Run the jobs until Ctrl-C or a stop request. Raises if a job fails."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass  # Windows; Ctrl-C still raises KeyboardInterrupt there
    tasks = [asyncio.ensure_future(job) for job in (stop.wait(), *jobs)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(udp_port, ws_port, http_port, log_dir, record=True):
    app = App(log_dir, record)
    receiver = Receiver(udp_port, app.on_packet)
    web.serve(http_port, log_dir)
    receiver.start()
    print(f"[udp]   listening on port {udp_port}")
    try:
        await until_stopped(LiveFeed(app.state, ws_port, app.on_command).run(),
                            app.save_when_idle())
    finally:
        print("[init]  stopping")
        receiver.stop()
        app.save("shutdown")
