import subprocess
import sys

import pytest

from f1telemetry import startup
from running import App, spare_ports, wait_until

HOLD_CONNECTION = """
import socket, sys, time
s = socket.create_connection(("127.0.0.1", int(sys.argv[1]))); print("in", flush=True)
time.sleep(60)
"""
LISTEN = """
import socket, sys, time
s = socket.socket(); s.bind(("127.0.0.1", int(sys.argv[1]))); s.listen()
print("in", flush=True); time.sleep(60)
"""


@pytest.fixture
def helper(tmp_path):
    """Runs a small program from another folder, as another app would."""
    started = []

    def start(code, port, name):
        path = tmp_path / name
        path.write_text(code)
        p = subprocess.Popen([sys.executable, path, str(port)], cwd=tmp_path,
                             stdout=subprocess.PIPE, text=True)
        started.append(p)
        assert p.stdout.readline() == "in\n"
        return p
    yield start
    for p in started:
        p.kill()
        p.wait()


def test_old_instance_is_replaced_and_connected_client_is_left_running(tmp_path, helper):
    old = App(tmp_path).wait_ready()
    browser = helper(HOLD_CONNECTION, old.http, "browser.py")
    new = App(tmp_path, ports=old.ports)
    wait_until(lambda: old.process.poll() is not None, what="the old app to stop")
    with new:
        assert browser.poll() is None
        assert new.talk()["speed"] == 0


@pytest.mark.parametrize("name", ["something.py", "server.py"])
def test_other_program_is_named_and_survives(helper, name):
    udp, ws, http = spare_ports()
    other = helper(LISTEN, http, name)
    with pytest.raises(startup.PortInUse) as e:
        startup.take_over(udp, [ws, http])
    assert str(http) in str(e.value) and name in str(e.value)
    assert other.poll() is None


def test_server_explains_a_busy_port(tmp_path, helper):
    ports = spare_ports()
    helper(LISTEN, ports[2], "something.py")
    app = App(tmp_path, ports=ports)
    assert app.process.wait(15) == 1
    assert "something.py" in app.output() and "Traceback" not in app.output()


def test_free_ports_need_nothing():
    udp, ws, http = spare_ports()
    startup.take_over(udp, [ws, http])
