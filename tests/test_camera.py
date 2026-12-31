"""Seam D: camera.v1 errors (camwatch-v1/AC-6), config.v1 settings (AC-8) and the config schema (AC-9).

The control port is a loopback server, ffmpeg is replaced at subprocess.run: no camera, no real password.
"""
from __future__ import annotations

import copy
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO

import numpy as np
import pytest
from jsonschema import Draft202012Validator
from PIL import Image

import camera
import config

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
SCRIPTS = ["camera.py", "rules.py", "towels.py", "watch.py", "view.py"]
PASSWORD = "test-password"
SECRET = "secret-value"  # stands for any value that must not be quoted
LIGHT = "Camera.WhiteLight"
OK_REPLY = {"Ret": 100}
LOGIN_REPLIES = [{"Ret": 100, "SessionID": "0x00000001", "AliveInterval": 20}, OK_REPLY]  # login, then keep-alive
SCRIPT_TIMEOUT_S = 60


def assert_safe(error: BaseException) -> None:
    """One line that holds no password, address or reply."""
    text = str(error)
    assert "\n" not in text
    assert not [word for word in (PASSWORD, SECRET, "rtsp://", "192.168.0.50") if word in text]


# --- control port (AC-6) ----------------------------------------------------------------------


def read_packet(stream: BinaryIO) -> None:
    head = stream.read(20)
    if len(head) == 20:
        stream.read(struct.unpack(camera.PACKET_HEAD, head)[-1])


def send_reply(conn: socket.socket, reply: dict | bytes) -> None:
    body = (reply if isinstance(reply, bytes) else json.dumps(reply).encode()) + b"\x0a\x00"
    conn.sendall(struct.pack(camera.PACKET_HEAD, 255, 0, 1, 0, 0, len(body)) + body)


@pytest.fixture
def control_port(monkeypatch) -> Iterator[Callable[..., None]]:
    """Start a one-connection camera that sends these replies, reads `then_read` more packets and closes."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(10)
    monkeypatch.setitem(camera.DVRIPCam.PORTS, "tcp", listener.getsockname()[1])
    monkeypatch.setitem(camera.CAMERAS["garage"], "host", "127.0.0.1")
    threads: list[threading.Thread] = []

    def start(replies: list[dict | bytes], then_read: int = 0, own_sound: bytes = b"") -> None:
        def serve() -> None:
            conn, _ = listener.accept()
            conn.settimeout(10)
            with conn, conn.makefile("rb") as stream:
                for reply in [*LOGIN_REPLIES, *replies]:
                    read_packet(stream)
                    send_reply(conn, reply)
                conn.sendall(own_sound)
                for _ in range(then_read):
                    read_packet(stream)

        threads.append(threading.Thread(target=serve))
        threads[0].start()

    yield start
    for thread in threads:
        thread.join(15)
    listener.close()


def test_closed_control_port_is_a_camera_error(monkeypatch):
    """camwatch-v1/AC-6"""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    monkeypatch.setitem(camera.DVRIPCam.PORTS, "tcp", port)
    monkeypatch.setitem(camera.CAMERAS["garage"], "host", "127.0.0.1")
    with pytest.raises(camera.CameraError, match="garage") as failure:
        camera.Camera().light()
    assert_safe(failure.value)


@pytest.mark.parametrize("replies", [
    pytest.param([], id="closes"),
    pytest.param([f"{SECRET} not json".encode()], id="not JSON"),
    pytest.param([OK_REPLY], id="setting left out"),
    pytest.param([{**OK_REPLY, LIGHT: []}], id="empty list"),
    pytest.param([{**OK_REPLY, LIGHT: SECRET}], id="text instead of an object"),
    pytest.param([{**OK_REPLY, LIGHT: {"WorkMode": "Close"}}, OK_REPLY, {**OK_REPLY, LIGHT: {"WorkMode": 7}}],
                 id="number instead of a mode"),
    pytest.param([{**OK_REPLY, LIGHT: {"WorkMode": "Close"}}, {"Ret": f"{SECRET}\nsecond line"}],
                 id="refusal code is a text"),
])
def test_malformed_control_replies_are_camera_errors(control_port, replies):
    """camwatch-v1/AC-6"""
    control_port(replies)
    with pytest.raises(camera.CameraError, match="garage") as failure:
        camera.Camera().light(True)
    assert_safe(failure.value)


def test_light_is_switched_and_read_back(control_port):
    """camwatch-v1/AC-6: a healthy camera still works."""
    control_port([{**OK_REPLY, LIGHT: [{"WorkMode": "Close"}]}, OK_REPLY, {**OK_REPLY, LIGHT: [{"WorkMode": "KeepOpen"}]}])
    assert camera.Camera().light(True) is True


SOUND = np.zeros(camera.AUDIO_CHUNK * 10, dtype=np.int16)  # sent as Start, 10 chunks, Stop


@pytest.mark.parametrize("packets_before_close", [pytest.param(3, id="early"), pytest.param(11, id="after the last chunk")])
def test_connection_lost_during_play_is_a_camera_error(control_port, packets_before_close):
    """camwatch-v1/AC-6"""
    control_port([OK_REPLY], then_read=packets_before_close)
    with pytest.raises(camera.CameraError, match="garage") as failure:
        camera.Camera().play(SOUND)
    assert_safe(failure.value)


def test_play_stops_soon_after_the_connection_is_lost(control_port):
    """camwatch-v1/AC-6: a 4 s sound is not played to its end into a closed connection."""
    control_port([OK_REPLY], then_read=3)
    cam, started = camera.Camera(), time.monotonic()
    with pytest.raises(camera.CameraError):
        cam.play(np.zeros(camera.AUDIO_RATE * 4, dtype=np.int16))
    assert time.monotonic() - started < 2


def test_play_ends_normally_while_the_camera_sends_its_own_sound(control_port):
    """camwatch-v1/AC-6: unread sound from the camera is not taken for a lost connection."""
    control_port([OK_REPLY], then_read=12, own_sound=b"\x01" * 200_000)
    assert camera.Camera().play(SOUND) is None


# --- stream (AC-6) ----------------------------------------------------------------------------


def jpeg() -> bytes:
    out = io.BytesIO()
    noise = np.random.default_rng(0).integers(0, 255, (64, 64, 3), dtype=np.uint8)
    Image.fromarray(noise).save(out, "JPEG")
    return out.getvalue()


def fake_ffmpeg(monkeypatch, frames: list[bytes] = (), sound: bytes = b"", code: int = 0,
                error: type[Exception] | None = None) -> None:
    def run(command: list[str], **kwargs: object) -> SimpleNamespace:
        if error:
            raise error(f"could not run {command}")
        for i, frame in enumerate(frames, 1):
            Path(command[-1].replace("%02d", f"{i:02d}")).write_bytes(frame)
        return SimpleNamespace(returncode=code, stdout=sound, stderr=f"401 for {command}".encode())

    monkeypatch.setattr(camera.subprocess, "run", run)


@pytest.mark.parametrize("frame", [
    pytest.param(jpeg()[:1500], id="truncated"),
    pytest.param(b"", id="empty"),
    pytest.param(b"not a picture", id="not an image"),
])
def test_damaged_frame_is_a_camera_error(monkeypatch, frame):
    """camwatch-v1/AC-6"""
    fake_ffmpeg(monkeypatch, frames=[jpeg(), frame])
    with pytest.raises(camera.CameraError, match="garage") as failure:
        camera.Camera().picture()
    assert "PermissionError" not in str(failure.value)  # a frame left open would hide the real failure on Windows
    assert_safe(failure.value)


@pytest.mark.parametrize("method, broken", [
    pytest.param(lambda c: c.picture(), {"code": 1}, id="picture: exit code"),
    pytest.param(lambda c: c.picture(), {"error": FileNotFoundError}, id="picture: no ffmpeg"),
    pytest.param(lambda c: c.listen(1), {"code": 1, "sound": b"\0\0"}, id="sound: exit code"),
    pytest.param(lambda c: c.listen(1), {"error": ValueError}, id="sound: refused argument"),
    pytest.param(lambda c: c.listen(1), {"sound": b"\0\0\0"}, id="sound: odd length"),
    pytest.param(lambda c: c.listen(1), {}, id="sound: none"),
])
def test_ffmpeg_failures_never_carry_the_address(monkeypatch, method, broken):
    """camwatch-v1/AC-6"""
    fake_ffmpeg(monkeypatch, **broken)
    with pytest.raises(camera.CameraError, match="garage") as failure:
        method(camera.Camera())
    assert_safe(failure.value)


def test_picture_is_the_mean_of_the_frames(monkeypatch):
    """camwatch-v1/AC-6: good frames still make a picture."""
    fake_ffmpeg(monkeypatch, frames=[jpeg(), jpeg()])
    picture = camera.Camera().picture()
    assert (picture.shape, picture.dtype) == ((64, 64, 3), np.float32)


# --- settings (AC-8) --------------------------------------------------------------------------


def use_config(monkeypatch, folder: Path, content: dict | str | bytes) -> None:
    text = json.dumps(content) if isinstance(content, dict) else content
    path = folder / "site.json"
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    monkeypatch.setenv("CAMWATCH_CONFIG", str(path))


def example(**changes: object) -> dict:
    return {**copy.deepcopy(EXAMPLE), **changes}


def one_camera(**entry: object) -> dict:
    return example(cameras={"garage": {"host": "127.0.0.1", **entry}})


def leak_watch(**changes: object) -> dict:
    return example(leak_watch={**copy.deepcopy(EXAMPLE["leak_watch"]), **changes})


THREE_CORNERS = [[1, 1], [9, 1], [9, 9]]


@pytest.mark.parametrize("mark", [pytest.param("", id="plain"), pytest.param("\ufeff", id="byte-order mark")])
def test_env_file_with_a_byte_order_mark_is_read(monkeypatch, tmp_path, mark):
    """camwatch-v1/AC-8"""
    monkeypatch.delenv("CAMERA_PASSWORD")
    (tmp_path / ".env").write_text(f"{mark}CAMERA_PASSWORD=from-file\n", encoding="utf-8")
    use_config(monkeypatch, tmp_path, mark + json.dumps(EXAMPLE))
    assert config.password(config.load()) == "from-file"


@pytest.mark.parametrize("content, named", [
    pytest.param(f'{{"cameras": {SECRET}', "JSON", id="not JSON"),
    pytest.param("[" * 100_000, "JSON", id="nested too deep"),
    pytest.param(b'{"cameras": "\xff"}', "UTF-8", id="not UTF-8"),
    pytest.param("[]", "type", id="not an object"),
    pytest.param({"password_var": "X"}, "cameras", id="no cameras"),
    pytest.param(leak_watch(zones={"A": THREE_CORNERS}), r"leak_watch\.zones\.A\b.*minItems", id="3 corners"),
    pytest.param(leak_watch(zones={"A\nB": THREE_CORNERS}), r"leak_watch\.zones\.A\\nB", id="line break in a name"),
    pytest.param(leak_watch(edge_hints={"middle": SECRET}), r"leak_watch\.edge_hints\.middle", id="unknown edge"),
    pytest.param(leak_watch(camera=SECRET), r"leak_watch\.camera", id="unknown camera"),
    pytest.param(one_camera(host=f"{SECRET}\n"), r"cameras\.garage\.host", id="host ends in a line break"),
    pytest.param(one_camera(rtsp_url=f"http://{SECRET}@x/"), r"cameras\.garage\.rtsp_url", id="another scheme"),
    pytest.param(one_camera(rtsp_url=f"rtsp://{SECRET}\n@x/"), r"cameras\.garage\.rtsp_url", id="control character"),
    pytest.param(example(password_var="NAME\n"), "password_var", id="variable name ends in a line break"),
    pytest.param(json.dumps(example(extra={"deep": [0, float("nan")]})), r"extra\.deep\.1", id="NaN"),
    pytest.param('{"cameras": {"a": {"host": "h"}}, "extra": 1e999}', "extra", id="1e999"),
    pytest.param(f'{{"cameras": {{"a": {{"host": "h"}}}}, "extra": 1{"0" * 400}}}', "extra", id="huge whole number"),
])
def test_bad_config_is_a_named_error_without_values(monkeypatch, tmp_path, content, named):
    """camwatch-v1/AC-8"""
    use_config(monkeypatch, tmp_path, content)
    with pytest.raises(config.ConfigError, match=named) as failure:
        config.load()
    assert "site.json" in str(failure.value)
    assert_safe(failure.value)


def test_missing_config_names_the_file(monkeypatch, tmp_path):
    """camwatch-v1/AC-8"""
    monkeypatch.setenv("CAMWATCH_CONFIG", str(tmp_path / "absent.json"))
    with pytest.raises(config.ConfigError, match="absent.json"):
        config.load()


@pytest.mark.parametrize("env_file", [pytest.param("absent", id="no file"), pytest.param(".", id="a folder")])
def test_missing_password_names_the_keys_not_the_values(monkeypatch, tmp_path, env_file):
    """camwatch-v1/AC-8"""
    monkeypatch.delenv("CAMERA_PASSWORD")
    with pytest.raises(config.ConfigError, match="env_file") as failure:
        config.password({"_dir": str(tmp_path), "env_file": env_file})
    assert str(tmp_path) not in str(failure.value)


@pytest.mark.parametrize("url", [
    f"rtsp://{SECRET}/{{channel}}", f"rtsp://{SECRET}/{{host.__class__}}", f"rtsp://{SECRET}/{{user!r}}",
    f"rtsp://{SECRET}/{{password:>9}}", f"rtsp://{SECRET}/{{0}}", f"rtsp://{SECRET}/{{{{host}}}}", f"rtsp://{SECRET}/{{",
])
def test_address_that_cannot_be_filled_in_is_a_config_error(monkeypatch, url):
    """camwatch-v1/AC-8"""
    monkeypatch.setitem(camera.CAMERAS["garage"], "rtsp_url", url)
    with pytest.raises(config.ConfigError, match="rtsp_url") as failure:
        camera.Camera()
    assert_safe(failure.value)


def test_address_is_filled_in_once(monkeypatch):
    """camwatch-v1/AC-8: a password that looks like a placeholder stays as it is."""
    monkeypatch.setenv("CAMERA_PASSWORD", "{host}")
    monkeypatch.setitem(camera.CAMERAS["garage"], "rtsp_url", "rtsp://{user}:{password}@{host}/1")
    assert camera.Camera().rtsp_url == "rtsp://admin:{host}@192.168.0.50/1"


@pytest.mark.parametrize("file_name", ["absent.json", "site.json"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_every_script_ends_with_one_line_on_a_bad_config(tmp_path, script, file_name):
    """camwatch-v1/AC-8: `{}` names no camera, so no script can get past its imports, whatever config.py does."""
    (tmp_path / "site.json").write_text("{}", encoding="utf-8")
    ended = subprocess.run([sys.executable, str(ROOT / script)], cwd=tmp_path, capture_output=True, text=True,
                           timeout=SCRIPT_TIMEOUT_S, creationflags=camera.NO_WINDOW,
                           env={**os.environ, "CAMWATCH_CONFIG": str(tmp_path / file_name)})
    lines = (ended.stdout + ended.stderr).splitlines()
    assert (ended.returncode, len(lines)) == (1, 1), lines[-3:]
    assert lines[0].startswith("config problem: ")


# --- schema (AC-9) ----------------------------------------------------------------------------

SCHEMA = Draft202012Validator(json.loads((ROOT / "contracts" / "config.v1.json").read_text(encoding="utf-8")))


def test_example_config_matches_the_schema():
    """camwatch-v1/AC-9"""
    assert [error.json_path for error in SCHEMA.iter_errors(EXAMPLE)] == []


@pytest.mark.parametrize("broken", [
    pytest.param(leak_watch(zones={"A": THREE_CORNERS}), id="3 corners"),
    pytest.param(example(rules=[{**EXAMPLE["rules"][0], "then": [{"do": "light"}]}]), id="light without on"),
    pytest.param(example(rules=[{**EXAMPLE["rules"][0], "when": {"input": "brightness"}}]), id="no condition"),
])
def test_schema_refuses_broken_configs(broken):
    """camwatch-v1/AC-9"""
    assert not SCHEMA.is_valid(broken)
