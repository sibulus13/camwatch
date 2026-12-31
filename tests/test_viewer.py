"""The viewer on a loopback port, started through its real main(), with a fake camera, clock and browser."""
from __future__ import annotations

import io
import json
import os
import queue
import re
import socket
import struct
import threading
from email import message_from_bytes
from email.message import Message
from types import SimpleNamespace
from typing import Callable, Iterator, NamedTuple

import numpy as np
import pytest
from PIL import Image

import config
import view
from camera import CameraError

WAIT_S = 5
SLOW_S = 60  # longer than the viewer's idle limit


class Answer(NamedTuple):
    status: int
    headers: Message
    body: bytes


class FakeCamera:
    def __init__(self) -> None:
        self.pictures = 0
        self.shape = (300, 600)  # holds every zone of config.example.json
        self.before_picture: Callable[[], None] = lambda: None

    def picture(self) -> np.ndarray:
        self.pictures += 1
        self.before_picture()
        return np.full((*self.shape, 3), 200, dtype=np.float32)


class RunningViewer:
    def __init__(self) -> None:
        self.camera = FakeCamera()
        self.now = 0.0  # the viewer's clock
        self.opened: queue.Queue[str] = queue.Queue()  # pages sent to the browser
        self.captions: list[str] = []
        self.port = 0

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=view.main, daemon=True)
        thread.start()
        return thread

    def ask(self, method: str, path: str, **headers: str) -> Answer:
        """One request, read until the viewer closes the connection, so its handler has finished."""
        lines = {"Host": f"127.0.0.1:{self.port}"} | {k.replace("_", "-"): v for k, v in headers.items()}
        text = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in lines.items()) + "\r\n"
        with socket.create_connection(("127.0.0.1", self.port), timeout=WAIT_S) as connection:
            connection.sendall(text.encode("ascii"))
            head, _, body = connection.makefile("rb").read().partition(b"\r\n\r\n")
        status_line, _, header_lines = head.partition(b"\r\n")
        return Answer(int(status_line.split()[1]), message_from_bytes(header_lines), body)

    def ended(self) -> bool:
        self.thread.join(WAIT_S)
        return not self.thread.is_alive()


@pytest.fixture
def viewer(monkeypatch, tmp_path) -> Iterator[RunningViewer]:
    running = RunningViewer()
    real_render = view.render

    def render(picture, wet_by_zone, caption=""):
        running.captions.append(caption)
        return real_render(picture, wet_by_zone, caption)

    real_viewer = view.Viewer

    def create_server(*args):
        running.server = real_viewer(*args)
        return running.server

    monkeypatch.setattr(view, "Viewer", create_server)
    monkeypatch.setattr(view, "PORT", 0)  # any free port
    monkeypatch.setattr(view, "POLL_S", 0.02)
    monkeypatch.setattr(view, "RUN", tmp_path)
    monkeypatch.setattr(view, "Camera", lambda name: running.camera)
    monkeypatch.setattr(view, "render", render)
    monkeypatch.setattr(view, "time", SimpleNamespace(monotonic=lambda: running.now))
    monkeypatch.setattr(view, "webbrowser", SimpleNamespace(open=running.opened.put))
    running.thread = running.start()
    running.port = int(running.opened.get(timeout=WAIT_S).rstrip("/").rpartition(":")[2])
    yield running
    running.now += 1000 * SLOW_S
    running.thread.join(WAIT_S)


def test_bad_zone_is_shown_in_the_picture(viewer):
    """camwatch-v1/AC-2"""
    viewer.camera.shape = (300, 400)  # zone B reaches x = 500
    assert viewer.ask("GET", "/live.jpg").status == 200
    assert re.search(r"config problem: .*\bB\b", viewer.captions[-1])
    assert viewer.ask("GET", "/").status == 200


def test_missing_password_ends_with_one_line(monkeypatch, tmp_path):
    """camwatch-v1/AC-8: SystemExit with a text prints that text and exits with code 1."""
    opened: list[str] = []
    monkeypatch.delenv("CAMERA_PASSWORD")
    monkeypatch.setitem(config.CONFIG, "_dir", str(tmp_path))  # no .env there
    monkeypatch.setattr(view, "PORT", 0)
    monkeypatch.setattr(view, "webbrowser", SimpleNamespace(open=opened.append))
    monkeypatch.setattr(view, "IDLE_S", 0)  # a viewer that starts anyway ends at once
    with pytest.raises(SystemExit) as end:
        view.main()
    assert re.fullmatch(r"config problem: .+", end.value.code)
    assert opened == []


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
@pytest.mark.parametrize("method, path", [("POST", "/stop"), ("GET", "/live.jpg"), ("OPTIONS", "/")])
def test_cross_site_requests_are_refused(viewer, method, path, site):
    """camwatch-v1/AC-13"""
    assert viewer.ask(method, path, Sec_Fetch_Site=site).status == 403
    assert viewer.camera.pictures == 0
    assert viewer.ask("GET", "/").status == 200  # still running


@pytest.mark.parametrize("method, path, headers", [
    ("GET", "/live.jpg", {"Origin": "http://evil.example", "Upgrade": "websocket", "Connection": "Upgrade"}),
    ("POST", "/stop", {"Origin": "http://evil.example"}),
    ("POST", "/stop", {"Origin": "null"}),
    ("POST", "/stop", {"Origin": "http://127.0.0.1:1"}),  # another program's page on this PC
])
def test_foreign_origin_and_websocket_are_refused(viewer, method, path, headers):
    """camwatch-v1/AC-13"""
    assert viewer.ask(method, path, **headers).status == 403
    assert viewer.camera.pictures == 0
    assert viewer.ask("GET", "/").status == 200  # still running


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"}, {"Sec_Fetch_Site": "cross-site"}, {"Origin": "null"},
])
def test_refused_request_is_not_activity(viewer, headers):
    """camwatch-v1/AC-13"""
    viewer.now = view.IDLE_S - 1
    assert viewer.ask("GET", "/", **headers).status == 403
    viewer.now = view.IDLE_S
    assert viewer.ended()


@pytest.mark.parametrize("method, path", [("POST", "/stop"), ("GET", "/live.jpg")])
@pytest.mark.parametrize("headers", [{}, {"Sec_Fetch_Site": "same-origin"}, {"Sec_Fetch_Site": "none"}])
def test_own_page_requests_are_served(viewer, method, path, headers):
    """camwatch-v1/AC-13"""
    answer = viewer.ask(method, path, **headers)
    assert answer.status == 200
    assert answer.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert answer.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_own_origin_may_stop_the_viewer(viewer, host):
    """camwatch-v1/AC-13"""
    own = f"{host}:{viewer.port}"
    assert viewer.ask("POST", "/stop", Host=own, Origin=f"http://{own}").status == 200


def test_unknown_path_is_not_found(viewer):
    """camwatch-v1/AC-13: viewer-http.v1, any other path"""
    assert viewer.ask("GET", "/live.jpgs").status == 404
    assert viewer.camera.pictures == 0


def test_only_this_pc_can_connect(viewer):
    """camwatch-v1/AC-13: viewer-http.v1, on 127.0.0.1 only"""
    assert viewer.server.server_address[0] == "127.0.0.1"


def test_page_closed_during_a_picture_is_silent(viewer, capsys):
    """camwatch-v1/AC-14"""
    page = socket.create_connection(("127.0.0.1", viewer.port), timeout=WAIT_S)
    page.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
    viewer.camera.before_picture = page.close  # with this linger setting, closing resets the connection
    page.sendall(f"GET /live.jpg HTTP/1.1\r\nHost: 127.0.0.1:{viewer.port}\r\n\r\n".encode("ascii"))
    assert viewer.ask("GET", "/").status == 200  # served after the closed one
    assert viewer.camera.pictures == 1
    assert capsys.readouterr().err == ""


def test_other_errors_are_still_printed(viewer, monkeypatch, capsys):
    """camwatch-v1/AC-14"""
    monkeypatch.setattr(view, "PAGE", None)
    with socket.create_connection(("127.0.0.1", viewer.port), timeout=WAIT_S) as page:
        page.sendall(f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{viewer.port}\r\n\r\n".encode("ascii"))
        page.makefile("rb").read()  # until the viewer has finished the request
    assert "AttributeError" in capsys.readouterr().err


def test_silent_connection_does_not_block(viewer):
    """camwatch-v1/AC-14"""
    with socket.create_connection(("127.0.0.1", viewer.port)):
        assert viewer.ask("GET", "/").status == 200  # gives up after WAIT_S


def test_reload_keeps_the_viewer(viewer):
    """camwatch-v1/AC-14"""
    page = viewer.ask("GET", "/").body.decode("utf-8")
    assert not re.search("pagehide|unload|visibilitychange", page)
    assert viewer.ask("GET", "/").status == 200


def unreachable() -> None:
    raise CameraError("no answer")


@pytest.mark.parametrize("phase, failure, caption", [
    ("waiting", lambda: None, "watch: waiting"),
    ("waiting", unreachable, "camera not reachable: no answer"),
    ("armed", lambda: None, "no picture: FileNotFoundError"),  # armed, but there is no dry.npy
])
def test_slow_or_failed_picture_keeps_the_viewer(viewer, tmp_path, phase, failure, caption):
    """camwatch-v1/AC-14"""
    (tmp_path / "state.json").write_text(json.dumps({"phase": phase}), encoding="utf-8")

    def slow() -> None:
        viewer.now += SLOW_S
        failure()

    viewer.camera.before_picture = slow
    answer = viewer.ask("GET", "/live.jpg?1")
    assert Image.open(io.BytesIO(answer.body)).format == "JPEG"
    assert viewer.captions[-1].endswith(caption)
    assert viewer.ask("GET", "/").status == 200


def test_picture_of_another_size_gets_its_own_zone_masks(viewer):
    """camwatch-v1/AC-14: zones.v1 lets a caller keep the masks only while the picture shape stays the same"""
    viewer.ask("GET", "/live.jpg")
    viewer.camera.shape = (400, 700)
    viewer.ask("GET", "/live.jpg")
    assert viewer.captions[-1].endswith("watch: waiting")


def press_stop(viewer: RunningViewer) -> None:
    assert viewer.ask("POST", "/stop").body == b"stopped"


def go_idle(viewer: RunningViewer) -> None:
    viewer.now = view.IDLE_S - 1
    assert viewer.ask("GET", "/").status == 200  # activity: the idle time starts again
    viewer.now += view.IDLE_S - 1
    assert viewer.ask("GET", "/").status == 200
    viewer.now += view.IDLE_S


@pytest.mark.parametrize("end", [press_stop, go_idle])
def test_stop_and_idle_end_the_viewer(viewer, end):
    """camwatch-v1/AC-14"""
    end(viewer)
    assert viewer.ended()


def test_second_start_hands_over(viewer, monkeypatch):
    """camwatch-v1/AC-14"""
    monkeypatch.setattr(view, "PORT", viewer.port)
    second = viewer.start()
    second.join(WAIT_S)
    assert not second.is_alive()
    assert list(viewer.opened.queue) == [f"http://127.0.0.1:{viewer.port}/"]
    assert viewer.ask("GET", "/").status == 200  # the first one still serves
