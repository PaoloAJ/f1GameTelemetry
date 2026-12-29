"""Connects the parts: game packets in, dashboard and recordings out."""

import asyncio
import signal
import threading
import time

from . import web
from .converter import ConversionQueue
from .live import LiveFeed, LiveState
from .receiver import FORMAT, FrameBuilder, Receiver
from .recorder import Recorder


class App:
    def __init__(self, log_dir, record):
        self.state = LiveState()
        self.frames = FrameBuilder(self.on_frame)
        self.log_dir = log_dir
        self.recorder = None
        self._unfinished = []       # files that could not be finished
        if record:
            self.conversions = ConversionQueue(self.on_saved, self.on_not_saved)
            self.recorder = Recorder(log_dir, self.on_status, self.on_closed)

    def start(self):
        if self.recorder:
            self.conversions.recover(self.log_dir)      # before a new file appears
            self.recorder.start()

    def on_frame(self, frame):
        if self.recorder:
            self.recorder.submit(frame)     # first, it matters more than the display
        self.state.apply(frame)

    def on_command(self, command):
        if command.get("cmd") == "save" and self.recorder:
            self.recorder.save()

    # -- a recording's life: status updates, closed, then saved --------------

    def on_status(self, status):
        self.state.set(recording=status)

    def on_closed(self, path, reason):
        print(f"[log]   recording ended ({reason}), saving {path.name}")
        self.state.reset_sectors()
        self.conversions.add(path, reason)

    def on_saved(self, path, rows, reason):
        print(f"[log]   saved {path.name} ({rows:,} rows)")
        self.state.set(savedNotice={"file": path.name, "rows": rows, "reason": reason,
                                    "at": time.time()})
        self._finish({"state": "saved", "file": path.name, "rows": rows, "message": None})

    def on_not_saved(self, path, error):
        """Shown next to the recording status, so it cannot hide a running recording."""
        print(f"[log]   could not finish {path.name}: {error}")
        self._unfinished.append(path.name)
        more = len(self._unfinished) - 1
        self.state.set(unfinished=f"could not finish {self._unfinished[0]}"
                                  + (f" and {more} more" if more else "")
                                  + ", will try again next start")
        self._finish(None)

    def _finish(self, status):
        now = self.state.snapshot()["recording"]
        if not now or now["state"] not in ("recording", "failed"):  # not on the next one yet
            self.state.set(recording=status)

    async def watch(self):
        """Tell the dashboard if the game is sending something we cannot use."""
        while True:
            wrong = self.frames.wrong_format
            self.state.set(problem=wrong and f"game is sending the {wrong} format, "
                                             f"set UDP Format to {FORMAT}")
            await asyncio.sleep(0.25)

    async def finish(self):
        """Close the recording, then wait for it to be saved. A second Ctrl-C skips
        the wait; the save carries on by itself."""
        if not self.recorder:
            return
        self.recorder.close()
        saved, skip = threading.Event(), asyncio.Event()
        threading.Thread(target=lambda: (self.conversions.wait(), saved.set()),
                         daemon=True).start()
        _on_stop_signal(skip.set)
        await asyncio.sleep(0.05)
        if not saved.is_set():
            print("[log]   saving, press Ctrl-C again to leave without waiting")
        while not saved.is_set() and not skip.is_set():
            await asyncio.sleep(0.05)


def _on_stop_signal(action):
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, action)
        except NotImplementedError:
            pass  # Windows; Ctrl-C still raises KeyboardInterrupt there


async def until_stopped(*jobs):
    """Run the jobs until Ctrl-C or a stop request. Raises if a job fails."""
    stop = asyncio.Event()
    _on_stop_signal(stop.set)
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
    app.start()
    receiver.start()
    print(f"[udp]   listening on port {udp_port}")
    try:
        await until_stopped(LiveFeed(app.state, ws_port, app.on_command).run(), app.watch())
    finally:
        print("[init]  stopping")
        receiver.stop()
        if app.frames.late_packets:
            print(f"[udp]   {app.frames.late_packets:,} packets arrived too late to use")
        await app.finish()
