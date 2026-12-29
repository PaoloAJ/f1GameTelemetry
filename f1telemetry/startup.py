"""Makes sure our ports are free, by stopping an older copy of this app.

Only programs *listening* on a port count. A browser with the dashboard open is
also connected to it, and must be left alone.
"""

import os
import signal
import subprocess
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
OUR_COMMANDS = ("server.py", "replay.py")


class PortInUse(Exception):
    """Another program has a port we need."""


def _output(*command):
    return subprocess.run(command, capture_output=True, text=True, timeout=5).stdout


def _holders(udp_port, tcp_ports):
    """Every other process holding one of the ports, as {pid: port}."""
    searches = [(udp_port, ["-iUDP:%d" % udp_port])] if udp_port else []
    searches += [(p, ["-iTCP:%d" % p, "-sTCP:LISTEN"]) for p in tcp_ports]
    found = {}
    for port, args in searches:
        for pid in _output("lsof", "-nP", "-t", *args).split():
            if int(pid) != os.getpid():
                found[int(pid)] = port
    return found


def _is_ours(pid, command):
    if not any(name in command for name in OUR_COMMANDS):
        return False
    folder = _output("lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn")
    return str(PROJECT) in command or f"n{PROJECT}\n" in folder


def _short(command):
    """The command without its folders, so the useful part is readable."""
    return " ".join(word.rsplit("/", 1)[-1] for word in command.split())[:120]


def take_over(udp_port, tcp_ports, wait=15.0):
    """Stop an older copy of this app and wait for its ports. It gets `wait`
    seconds to save and exit. Pass None for a port you do not need. Raises PortInUse if another program has a port."""
    try:
        holders = _holders(udp_port, tcp_ports)
        for pid, port in holders.items():
            command = _output("ps", "-o", "command=", "-p", str(pid)).strip()
            if command and not _is_ours(pid, command):
                raise PortInUse(f"port {port} is being used by another program: "
                                f"{_short(command)} (pid {pid}). Close it and try again.")
        for pid in holders:
            print(f"[init]  stopping the copy that is already running (pid {pid})")
            _signal(pid, signal.SIGTERM)

        end = time.monotonic() + wait
        while holders and time.monotonic() < end:
            time.sleep(0.1)
            holders = _holders(udp_port, tcp_ports).keys() & holders.keys()
        for pid in holders:
            print(f"[init]  it did not stop in time, forcing it (pid {pid})")
            _signal(pid, signal.SIGKILL)
        if holders:
            time.sleep(0.5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return  # no lsof here; a busy port will show up as an error when we use it


def _signal(pid, sig):
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        pass
