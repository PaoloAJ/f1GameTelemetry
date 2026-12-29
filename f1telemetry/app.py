"""Connects the parts: game packets in, dashboard and recordings out."""

import asyncio
import signal
import threading
import time

from . import web
from .live import LiveFeed, LiveState
from .receiver import FORMAT, FrameBuilder, Receiver

IDLE_SECONDS = 8            # no movement for this long ends a session


class App:
    def __init__(self, log_dir, record):
        self.state = LiveState()
        self.frames = FrameBuilder(self.on_frame)
        self.logger = None
        self.logging = threading.Lock()     # packets and saves come from two threads
        if record:
            from logger import SessionLogger
            self.logger = SessionLogger(str(log_dir))

    def on_frame(self, frame):
        self.state.apply(frame)
        if self.logger:
            with self.logging:
                self.logger.on_frame(frame)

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

    async def watch(self):
        """Report problems, and save once the car has been still for a while."""
        last, since, moved = None, time.monotonic(), False
        while True:
            await asyncio.sleep(0.25)
            wrong = self.frames.wrong_format
            self.state.set(problem=wrong and f"game is sending the {wrong} format, "
                                             f"set UDP Format to {FORMAT}")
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
    receiver = Receiver(app.frames, udp_port)
    web.serve(http_port, log_dir)
    receiver.start()
    print(f"[udp]   listening on port {udp_port}")
    try:
        await until_stopped(LiveFeed(app.state, ws_port, app.on_command).run(),
                            app.watch())
    finally:
        print("[init]  stopping")
        receiver.stop()
        app.save("shutdown")
