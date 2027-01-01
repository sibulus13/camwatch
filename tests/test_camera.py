"""Seam D: camera.v1 errors (camwatch-v1/AC-6), config.v1 settings (AC-8) and the config schema (AC-9);
stored pictures (watch-replay-v1/AC-11, AC-12, AC-14).

The control port is a loopback server, ffmpeg is replaced at subprocess.run: no camera, no real password.
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import datetime, timedelta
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
LIGHT, VOLUME = "Camera.WhiteLight", "fVideo.Volume"
OK_REPLY = {"Ret": 100}
LOGIN_REPLIES = [{"Ret": 100, "SessionID": "0x00000001", "AliveInterval": 20}, OK_REPLY]  # login, then keep-alive
SCRIPT_TIMEOUT_S = 60


def assert_safe(error: BaseException) -> None:
    """One line that holds no password, address or reply."""
    text = str(error)
    assert "\n" not in text
    assert not [word for word in (PASSWORD, SECRET, "rtsp://", "192.168.0.50") if word in text]


# --- control port (AC-6) ----------------------------------------------------------------------


def read_packet(stream: BinaryIO) -> bytes:
    head = stream.read(20)
    return stream.read(struct.unpack(camera.PACKET_HEAD, head)[-1]) if len(head) == 20 else b""


def send_reply(conn: socket.socket, reply: dict | bytes) -> None:
    body = (reply if isinstance(reply, bytes) else json.dumps(reply).encode()) + b"\x0a\x00"
    conn.sendall(struct.pack(camera.PACKET_HEAD, 255, 0, 1, 0, 0, len(body)) + body)


@pytest.fixture
def control_port(monkeypatch) -> Iterator[Callable[..., list[bytes]]]:
    """Start a camera that sends these replies, reads `then_read` more packets and closes.

    It takes one connection; with `again`, a second one that gets those replies instead.
    Returns the list that fills with what the camera received.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(10)
    monkeypatch.setitem(camera.DVRIPCam.PORTS, "tcp", listener.getsockname()[1])
    monkeypatch.setitem(camera.CAMERAS["garage"], "host", "127.0.0.1")
    threads: list[threading.Thread] = []

    def start(replies: list[dict | bytes], then_read: int = 0, own_sound: bytes = b"",
              login: list[dict] = LOGIN_REPLIES, pause_s: float = 0, again: list[dict | bytes] | None = None) -> list[bytes]:
        received: list[bytes] = []

        def serve() -> None:
            for script in [replies] if again is None else [replies, again]:
                serve_one(script)

        def serve_one(replies: list[dict | bytes]) -> None:
            conn, _ = listener.accept()
            conn.settimeout(10)
            with conn, conn.makefile("rb") as stream:
                for reply in [*login, *replies]:
                    received.append(read_packet(stream))
                    send_reply(conn, reply)
                with suppress(OSError):  # the caller may hang up first
                    for i in range(len(own_sound) if pause_s else 0):  # one byte at a time
                        conn.sendall(own_sound[i:i + 1])
                        time.sleep(pause_s)
                    conn.sendall(b"" if pause_s else own_sound)
                    for _ in range(then_read):
                        received.append(read_packet(stream))

        threads.append(threading.Thread(target=serve))
        threads[0].start()
        return received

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


REFUSED = {"Ret": 203, "Error": SECRET}


@pytest.mark.parametrize("method, script, named", [
    pytest.param(lambda c: c.light(), {"replies": [], "login": [REFUSED]}, "refused the login", id="login"),
    pytest.param(lambda c: c.light(True), {"replies": [{**OK_REPLY, LIGHT: {"WorkMode": "Close"}}, REFUSED]},
                 rf"{LIGHT} refused \(code 203\)", id="setting"),
    pytest.param(lambda c: c.play(SOUND), {"replies": [REFUSED]}, r"speaker refused \(code 203\)", id="speaker"),
])
def test_refusals_are_named_camera_errors(control_port, method, script, named):
    """camwatch-v1/AC-6"""
    control_port(**script)
    with pytest.raises(camera.CameraError, match=f"garage: .*{named}") as failure:
        method(camera.Camera())
    assert_safe(failure.value)


def test_volume_is_set_on_both_sides_and_read_back(control_port):
    """camwatch-v1/AC-6: 0 (muted) is a level, not "only read"; the camera's other fields are kept."""
    before = {"AudioMode": "Single", "LeftVolume": 10, "RightVolume": 10}
    muted = {**before, "LeftVolume": 0, "RightVolume": 0}
    received = control_port([{**OK_REPLY, VOLUME: [before]}, OK_REPLY, {**OK_REPLY, VOLUME: [muted]}])
    assert camera.Camera().volume(0) == 0
    assert json.loads(received[3][:-2])[VOLUME] == [muted]  # after login, keep-alive and the first read


def test_volume_without_a_level_only_reads(control_port):
    """camwatch-v1/AC-6: the camera closes after one reply, so a write would fail."""
    control_port([{**OK_REPLY, VOLUME: [{"LeftVolume": 10, "RightVolume": 20}]}])
    assert camera.Camera().volume() == 10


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


@pytest.mark.parametrize("own_sound", [pytest.param(b"", id="silent camera"), pytest.param(b"\x01" * 200_000, id="streaming")])
def test_beep_longer_than_the_keep_alive_interval(monkeypatch, control_port, own_sound):
    """camwatch-v1/AC-6: the library's keep-alive timer must not use the connection while `play` owns it."""
    crashed: list[threading.ExceptHookArgs] = []
    monkeypatch.setattr(threading, "excepthook", crashed.append)  # would print the thread's traceback
    received = control_port([OK_REPLY], then_read=27, own_sound=own_sound,  # Start, 25 chunks, Stop
                            login=[{**LOGIN_REPLIES[0], "AliveInterval": 0.3}, OK_REPLY])
    camera.Camera().play(np.zeros(camera.AUDIO_RATE, dtype=np.int16))
    assert crashed == []
    assert b"KeepAlive" not in b"".join(received[3:])


# --- command line -----------------------------------------------------------------------------


@pytest.fixture
def played(monkeypatch) -> list[np.ndarray]:
    sounds: list[np.ndarray] = []
    monkeypatch.setattr(camera.Camera, "play", lambda self, pcm: sounds.append(pcm))
    return sounds


@pytest.mark.parametrize("value", ["abc", "nan", "inf", "0", "-1", "60.5"])
def test_bad_beep_length_is_a_usage_error(monkeypatch, capsys, played, value):
    """camwatch-v1/AC-6: the same limits as a rule's beep."""
    monkeypatch.setattr(sys, "argv", ["camera.py", "beep", value])
    with pytest.raises(SystemExit) as ended:
        camera.main()
    assert (ended.value.code, played) == (2, [])
    assert "beep needs" in capsys.readouterr().err


@pytest.mark.parametrize("arguments, seconds", [([], 2), (["0.5"], 0.5), (["60"], 60)])
def test_beep_plays_for_the_given_length(monkeypatch, played, arguments, seconds):
    """camwatch-v1/AC-6"""
    monkeypatch.setattr(sys, "argv", ["camera.py", "beep", *arguments])
    assert camera.main() == 0
    assert [len(sound) for sound in played] == [seconds * camera.AUDIO_RATE]


# --- stream (AC-6) ----------------------------------------------------------------------------


def jpeg(picture: Image.Image | None = None) -> bytes:
    """This picture, or noise, as a JPEG file."""
    out = io.BytesIO()
    noise = np.random.default_rng(0).integers(0, 255, (64, 64, 3), dtype=np.uint8)
    (picture or Image.fromarray(noise)).save(out, "JPEG")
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
    pytest.param(lambda c: c.picture(), {"code": 1, "frames": [jpeg()]}, id="picture: exit code after a frame"),
    pytest.param(lambda c: c.picture(), {}, id="picture: no frames"),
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
    """camwatch-v1/AC-6: good frames still make a picture, a one-channel frame included."""
    fake_ffmpeg(monkeypatch, frames=[jpeg(Image.new("L", (64, 64), 100)), jpeg(Image.new("RGB", (64, 64), (200, 200, 200)))])
    picture = camera.Camera().picture()
    assert (picture.shape, picture.dtype) == ((64, 64, 3), np.float32)
    assert picture.mean() == pytest.approx(150, abs=2)


# --- stored pictures (watch-replay-v1) --------------------------------------------------------

PC_NOW = datetime(2027, 1, 2, 12, 0)  # the camera's clock is one hour behind
TIME_REPLY = {**OK_REPLY, "OPTimeQuery": "2027-01-02 11:00:00"}


def stored_file(name: str, begin: str, end: str) -> dict:
    return {"FileName": f"/{SECRET}/{name}.h264", "BeginTime": f"2027-01-02 {begin}", "EndTime": f"2027-01-02 {end}"}


FIRST, SECOND = stored_file("first", "10:00:00", "10:05:00"), stored_file("second", "10:05:00", "10:10:00")
FILES = {**OK_REPLY, "OPFileQuery": [FIRST, SECOND]}
MIDDLE = datetime(2027, 1, 2, 11, 2)  # 10:02:00 on the camera's clock


def data_packet(body: bytes, code: int = 1426, claims: int | None = None) -> bytes:
    return struct.pack(camera.PACKET_HEAD, 255, 0, 1, 0, code, len(body) if claims is None else claims) + body


def keyframe(stamp: str = "2027-01-02 10:02:05", video: bytes = b"video") -> bytes:
    """Video behind the camera's own head, stamped with this time."""
    at, packed = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S"), 0
    for value, bits in ((at.year - 2000, 6), (at.month, 4), (at.day, 5), (at.hour, 5), (at.minute, 6), (at.second, 6)):
        packed = packed << bits | value
    return b"\x00\x00\x01\xfc\x02\x0c\x08\x08" + struct.pack("<II", packed, len(video)) + video


def transfer(video: bytes) -> bytes:
    """What the camera sends after the start: an empty message of another kind, the video, the empty packet."""
    return data_packet(b"", code=1421) + data_packet(video) + data_packet(b"")


@pytest.fixture
def stored(monkeypatch, tmp_path) -> Path:
    """Set both clocks and return the folder that holds the temporary folders."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None) -> datetime:
            return PC_NOW

    monkeypatch.setattr(camera, "datetime", Clock)
    monkeypatch.setattr(camera.tempfile, "tempdir", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("at, stamp, claimed, start", [
    pytest.param("11:02:00", "10:02:09", FIRST, "10:02:00", id="middle of a file"),
    pytest.param("11:04:55", "10:04:38", FIRST, "10:04:40", id="5 s before its end"),
    pytest.param("11:05:00", "10:05:00", SECOND, "10:05:00", id="start of the next"),
])
def test_stored_picture_uses_the_cameras_clock_and_the_right_file(monkeypatch, control_port, stored, at, stamp, claimed, start):
    """watch-replay-v1/AC-11"""
    fake_ffmpeg(monkeypatch, frames=[jpeg(Image.new("RGB", (64, 64), (level,) * 3)) for level in (100, 200)])
    received = control_port([TIME_REPLY, FILES, OK_REPLY], then_read=2, own_sound=transfer(keyframe(f"2027-01-02 {stamp}")))
    picture = camera.Camera().stored_picture(datetime.fromisoformat(f"2027-01-02 {at}"))
    assert (picture.shape, picture.dtype) == ((64, 64, 3), np.float32)
    assert picture.mean() == pytest.approx(150, abs=2)
    assert list(stored.iterdir()) == []

    for _ in range(100):  # the last packet may still be on its way to the fake camera
        if len(received) == 7:
            break
        time.sleep(0.05)
    query, *playback = [json.loads(packet[:-2]) for packet in received[3:]]  # after login, keep-alive and the clock
    moment = datetime.fromisoformat(f"2027-01-02 {at}") - timedelta(hours=1)
    assert (query["OPFileQuery"]["BeginTime"], query["OPFileQuery"]["EndTime"]) == (
        str(moment - timedelta(minutes=10)), str(moment + timedelta(minutes=1)))
    assert [step["OPPlayBack"]["Action"] for step in playback] == ["Claim", "DownloadStart", "DownloadStop"]
    for step in playback:
        assert step["OPPlayBack"]["Parameter"]["FileName"] == claimed["FileName"]
        assert (step["OPPlayBack"]["StartTime"], step["OPPlayBack"]["EndTime"]) == (f"2027-01-02 {start}", claimed["EndTime"])


def test_of_several_files_the_one_that_begins_last_is_read(monkeypatch, control_port, stored):
    """watch-replay-v1/AC-11"""
    fake_ffmpeg(monkeypatch, frames=[jpeg()])
    later = stored_file("later", "10:01:00", "10:03:00")
    received = control_port([TIME_REPLY, {**OK_REPLY, "OPFileQuery": [later, FIRST]}, OK_REPLY], then_read=1,
                            own_sound=transfer(keyframe()))
    assert camera.Camera().stored_picture(MIDDLE) is not None
    assert json.loads(received[4][:-2])["OPPlayBack"]["Parameter"]["FileName"] == later["FileName"]


def test_real_video_is_decoded_behind_the_cameras_heads(control_port, stored):
    """watch-replay-v1/AC-11: the real ffmpeg on a small made-up recording."""
    video = subprocess.run(
        [camera.imageio_ffmpeg.get_ffmpeg_exe(), "-f", "lavfi", "-i", "color=white:size=64x48:rate=12", "-frames:v", "12",
         "-f", "h264", "-"], capture_output=True, timeout=SCRIPT_TIMEOUT_S, creationflags=camera.NO_WINDOW, check=True).stdout
    control_port([TIME_REPLY, FILES, OK_REPLY], then_read=1, own_sound=transfer(keyframe(video=video)))
    picture = camera.Camera().stored_picture(MIDDLE)
    assert picture.shape == (48, 64, 3)
    assert picture.mean() > 250


def test_transfer_ends_at_its_byte_limit(monkeypatch, control_port, stored):
    """watch-replay-v1/AC-12: this camera never sends the empty packet."""
    monkeypatch.setattr(camera, "STORED_FETCH_S", 5)
    fake_ffmpeg(monkeypatch, frames=[jpeg()])
    control_port([TIME_REPLY, FILES, OK_REPLY], then_read=1, own_sound=data_packet(keyframe()) + data_packet(bytes(30_000)) * 21)
    assert camera.Camera().stored_picture(MIDDLE) is not None


def test_failing_stop_does_not_lose_the_picture(monkeypatch, control_port, stored):
    """watch-replay-v1/AC-12: the bytes are already there when the connection breaks."""
    def sendall(self, data: bytes) -> None:
        if b"DownloadStop" in data:
            raise ConnectionResetError
        send(self, data)

    send = camera.DeadlineSocket.sendall
    monkeypatch.setattr(camera.DeadlineSocket, "sendall", sendall)
    fake_ffmpeg(monkeypatch, frames=[jpeg()])
    control_port([TIME_REPLY, FILES, OK_REPLY], then_read=2, own_sound=transfer(keyframe()))
    assert camera.Camera().stored_picture(MIDDLE) is not None


@pytest.mark.parametrize("reply", [
    pytest.param({"Ret": 109}, id="code 109"),
    pytest.param({"Ret": 119}, id="code 119"),
    pytest.param(OK_REPLY, id="no list"),
    pytest.param({"Ret": 110, "OPFileQuery": []}, id="empty list"),
    pytest.param({"Ret": 111, "OPFileQuery": [SECOND]}, id="no file that fits"),
])
def test_no_recording_is_none(control_port, stored, reply):
    """watch-replay-v1/AC-12"""
    control_port([TIME_REPLY, reply])
    assert camera.Camera().stored_picture(MIDDLE) is None
    assert list(stored.iterdir()) == []


FOUND = [TIME_REPLY, FILES, OK_REPLY]


@pytest.mark.parametrize("script, named", [
    pytest.param({"replies": [], "login": [REFUSED]}, "refused the login", id="login"),
    pytest.param({"replies": [OK_REPLY]}, r"failed \(TypeError", id="no clock"),
    pytest.param({"replies": [TIME_REPLY, REFUSED]}, r"code 203", id="another code"),
    pytest.param({"replies": [TIME_REPLY, {"Ret": f"{SECRET}\n"}]}, r"code unknown", id="code is a text"),
    pytest.param({"replies": [TIME_REPLY, {**OK_REPLY, "OPFileQuery": [{"FileName": SECRET}]}]},
                 r"failed \(KeyError", id="file without times"),
    pytest.param({"replies": [TIME_REPLY, FILES, REFUSED]}, r"code 203", id="refused claim"),
    pytest.param({"replies": FOUND, "then_read": 1, "own_sound": data_packet(keyframe())},
                 r"failed \(ConnectionError", id="closes"),
    pytest.param({"replies": FOUND, "then_read": 2}, r"failed \(TimeoutError", id="silent"),
    pytest.param({"replies": FOUND, "own_sound": transfer(keyframe()), "pause_s": 0.3},
                 r"failed \(TimeoutError", id="a byte now and then"),
    pytest.param({"replies": [TIME_REPLY], "own_sound": data_packet(json.dumps(FILES).encode() + b"\x0a\x00"),
                  "pause_s": 0.3}, r"failed \(TimeoutError", id="a slow file list"),
    pytest.param({"replies": FOUND, "then_read": 2, "own_sound": data_packet(keyframe(), claims=2_000_000_000)}, "ValueError",
                 id="2 GB packet"),
    pytest.param({"replies": FOUND, "then_read": 2, "own_sound": transfer(keyframe())},
                 "picture grab failed", id="no picture in it"),
    pytest.param({"replies": FOUND, "then_read": 2, "own_sound": transfer(keyframe("2027-01-02 10:12:00"))},
                 "another time", id="another time"),
    pytest.param({"replies": FOUND, "then_read": 2, "own_sound": transfer(b"video without a head")},
                 r"read \(ValueError", id="no time stamp"),
    pytest.param({"replies": FOUND, "then_read": 2, "own_sound": transfer(b"\x00\x00\x01\xfc" + bytes(12))},
                 r"read \(ValueError", id="stamp is no date"),
    pytest.param({"replies": FOUND, "then_read": 2, "own_sound": transfer(keyframe()[:9])},
                 r"read \(error", id="stamp cut off"),
])
def test_failed_fetch_is_a_camera_error(monkeypatch, control_port, stored, script, named):
    """watch-replay-v1/AC-12: one deadline over every wait, the library's own included."""
    monkeypatch.setattr(camera, "STORED_FETCH_S", 1.5)
    fake_ffmpeg(monkeypatch)  # finds no picture
    control_port(**{"login": [{**LOGIN_REPLIES[0], "AliveInterval": 0.4}, OK_REPLY], **script})
    started = time.monotonic()
    with pytest.raises(camera.CameraError, match=f"garage: .*{named}") as failure:
        camera.Camera().stored_picture(MIDDLE)
    assert time.monotonic() - started < 2.5
    assert_safe(failure.value)
    assert list(stored.iterdir()) == []
    timers = [thread for thread in threading.enumerate() if isinstance(thread, threading.Timer)]
    for timer in timers:  # the library's keep-alive was cancelled: none still waits to use the connection
        timer.join(1)
    assert not [timer for timer in timers if timer.is_alive()]


@pytest.mark.parametrize("broken", [
    pytest.param({"code": 1, "frames": [jpeg()]}, id="exit code"),
    pytest.param({"error": FileNotFoundError}, id="no ffmpeg"),
    pytest.param({"frames": [b"not a picture"]}, id="damaged frame"),
])
def test_failed_decoding_is_a_camera_error(monkeypatch, control_port, stored, broken):
    """watch-replay-v1/AC-12"""
    fake_ffmpeg(monkeypatch, **broken)
    control_port(FOUND, then_read=1, own_sound=transfer(keyframe()))
    with pytest.raises(camera.CameraError, match="garage") as failure:
        camera.Camera().stored_picture(MIDDLE)
    assert_safe(failure.value)
    assert str(stored) not in str(failure.value)
    assert list(stored.iterdir()) == []


# --- since when the card has recordings (leak-check-once-v1) -------------------------------------


def storage(*partitions: dict) -> dict:
    """One disk with these partitions, in the shape the probe saw."""
    return {**OK_REPLY, "StorageInfo": [{"PartNumber": len(partitions), "Partition": list(partitions)}]}


def partition(total: str, oldest: str) -> dict:
    return {"TotalSpace": total, "RemainSpace": "0x0", "OldStartTime": oldest, "NewEndTime": "2027-01-02 11:00:00"}


SMALL, LARGE = partition("0x405", "2026-12-01 08:00:00"), partition("0x72dd", "2026-12-25 10:00:00")
GOOD = [TIME_REPLY, storage(SMALL, LARGE)]


@pytest.mark.parametrize("reply, since", [
    pytest.param(storage(SMALL, LARGE), datetime(2026, 12, 25, 11), id="larger partition last"),
    pytest.param(storage(LARGE, SMALL), datetime(2026, 12, 25, 11), id="larger partition first"),
    # the contract's start is the oldest file: isolated old clips count, and the scan names the hole behind them (rule 5)
    pytest.param(storage(SMALL, partition("0x72dd", "2026-10-22 06:30:00")), datetime(2026, 10, 22, 7, 30), id="leftover clip"),
    pytest.param({**OK_REPLY, "StorageInfo": []}, None, id="no disk"),
    pytest.param({**OK_REPLY, "StorageInfo": None}, None, id="null"),
    pytest.param(storage(), None, id="no partition"),
    pytest.param(storage(partition("0x0", "0000-00-00 00:00:00")), None, id="no space"),
    pytest.param(storage(partition("0x72dd", "0000-00-00 00:00:00")), None, id="nothing recorded"),
])
def test_recorded_since(monkeypatch, control_port, stored, reply, since):
    """leak-check-once-v1/AC-13: the camera's clock is one hour behind."""
    codes: list[int] = []
    send = camera.DVRIPCam.send
    monkeypatch.setattr(camera.DVRIPCam, "send", lambda self, code, *rest: codes.append(code) or send(self, code, *rest))
    received = control_port([TIME_REPLY, reply])
    assert camera.Camera().recorded_since() == since
    assert (codes[-1], json.loads(received[-1][:-2])["Name"]) == (1020, "StorageInfo")


@pytest.mark.parametrize("first", [
    pytest.param([], id="closes"),
    pytest.param([TIME_REPLY, REFUSED], id="refuses"),
])
def test_recorded_since_survives_one_error(control_port, stored, first):
    """leak-check-once-v1/AC-13: one error must not cost the caller its whole window."""
    control_port(first, again=GOOD)
    assert camera.Camera().recorded_since() == datetime(2026, 12, 25, 11)


@pytest.mark.parametrize("script, named", [
    pytest.param({"replies": [], "login": [REFUSED]}, "refused the login", id="login"),
    pytest.param({"replies": [TIME_REPLY, REFUSED]}, "code 203", id="refusal"),
    pytest.param({"replies": [TIME_REPLY, {"Ret": f"{SECRET}\n"}]}, "code unknown", id="code is a text"),
    pytest.param({"replies": [TIME_REPLY, f"{SECRET} not json".encode()]}, r"failed \(JSONDecodeError", id="not JSON"),
    pytest.param({"replies": [TIME_REPLY, OK_REPLY]}, r"failed \(KeyError", id="storage left out"),
    pytest.param({"replies": [TIME_REPLY, storage({"TotalSpace": "0x72dd"})]}, r"failed \(KeyError", id="no times"),
    pytest.param({"replies": [TIME_REPLY, storage(partition("0x72dd", SECRET))]}, r"failed \(ValueError", id="time is a text"),
    pytest.param({"replies": [TIME_REPLY, storage(partition(SECRET, "2026-12-25 10:00:00"))]}, r"failed \(ValueError",
                 id="size is a text"),
    pytest.param({"replies": [TIME_REPLY, storage(partition("0x72dd", "2027-01-02 11:30:00"))]}, "in the future", id="future"),
    pytest.param({"replies": [TIME_REPLY], "then_read": 2}, r"failed \(TimeoutError", id="silence"),
    pytest.param({"replies": [TIME_REPLY], "then_read": 1, "own_sound": data_packet(b"", claims=2_000_000_000)},
                 r"failed \(ValueError", id="2 GB packet"),
    pytest.param({"replies": [TIME_REPLY], "own_sound": bytes([255]) * 400, "pause_s": 0.05, "again": None},
                 r"failed \((ValueError|TimeoutError)", id="endless bytes"),
    pytest.param({"replies": [TIME_REPLY], "own_sound": data_packet(b"[" * 200, claims=900_000), "pause_s": 0.05, "again": None},
                 r"failed \(TimeoutError", id="endless reply"),
])
def test_recorded_since_fails_as_a_camera_error(monkeypatch, control_port, stored, script, named):
    """leak-check-once-v1/AC-13: both tries share one deadline."""
    monkeypatch.setattr(camera, "STORED_FETCH_S", 1.5)
    if script.get("again", True) is not None:  # two tries fit into the deadline
        monkeypatch.setattr(camera, "CONTROL_TIMEOUT_S", 0.5)
        script = {**script, "again": script["replies"]}
    control_port(**script)
    started = time.monotonic()
    with pytest.raises(camera.CameraError, match=f"garage: .*{named}") as failure:
        camera.Camera().recorded_since()
    assert time.monotonic() - started < 2.5
    assert_safe(failure.value)


def test_keep_alive_never_runs_beside_a_read_with_a_deadline(monkeypatch, control_port, stored):
    """leak-check-once-v1/AC-13: an interval of 0 would let it take the library's lock and hang the caller for ever."""
    monkeypatch.setattr(threading, "Timer", lambda *args: pytest.fail("keep-alive was started"))
    control_port(GOOD, login=[{**LOGIN_REPLIES[0], "AliveInterval": 0}, OK_REPLY])
    assert camera.Camera().recorded_since() == datetime(2026, 12, 25, 11)


@pytest.mark.parametrize("since, code, line", [
    (datetime(2026, 12, 25, 11), 0, "recordings since 2026-12-25 11:00"),
    (None, 0, "no recordings"),
    (camera.CameraError("garage: away"), 1, "failed: garage: away"),
])
def test_status_prints_since_when_it_has_recordings(monkeypatch, capsys, since, code, line):
    """leak-check-once-v1/AC-13: a failure here does not hide the other values."""
    def recorded_since(self) -> datetime | None:
        if isinstance(since, Exception):
            raise since
        return since

    monkeypatch.setattr(camera.Camera, "recorded_since", recorded_since, raising=False)
    monkeypatch.setattr(camera.Camera, "light", lambda self: True)
    monkeypatch.setattr(camera.Camera, "volume", lambda self: 40)
    monkeypatch.setattr(camera.Camera, "picture", lambda self: np.full((4, 4, 3), 100, dtype=np.float32))
    monkeypatch.setattr(sys, "argv", ["camera.py", "status"])
    assert camera.main() == code
    status, recordings = capsys.readouterr().out.splitlines()
    assert "light on, volume 40" in status
    assert recordings == line


@pytest.mark.parametrize("value", [[], ["5"], ["1441"], ["30.5"], ["-30"], ["abc"]])
def test_stored_needs_6_to_1440_whole_minutes(monkeypatch, capsys, value):
    """watch-replay-v1/AC-14"""
    monkeypatch.setattr(camera.Camera, "stored_picture", lambda self, at: pytest.fail("asked the camera"))
    monkeypatch.setattr(sys, "argv", ["camera.py", "stored", *value])
    with pytest.raises(SystemExit) as ended:
        camera.main()
    assert ended.value.code == 2
    assert "stored needs" in capsys.readouterr().err


@pytest.mark.parametrize("picture, code, line", [
    (np.full((48, 64, 3), 100, dtype=np.float32), 0, r"2027-01-02 11:30: 64 x 48, brightness 100, \d+\.\d s"),
    (None, 1, r"no recording of 2027-01-02 11:30"),
])
def test_stored_prints_one_line(monkeypatch, capsys, stored, picture, code, line):
    """watch-replay-v1/AC-14"""
    asked: list[datetime] = []
    monkeypatch.setattr(camera.Camera, "stored_picture", lambda self, at: asked.append(at) or picture)
    monkeypatch.setattr(sys, "argv", ["camera.py", "stored", "30"])
    assert camera.main() == code
    assert asked == [PC_NOW - timedelta(minutes=30)]
    assert re.fullmatch(line + "\n", capsys.readouterr().out)


@pytest.mark.skipif(os.environ.get("HOMECUE_CAMERA_LIVE") != "1", reason="reads the real camera: set HOMECUE_CAMERA_LIVE=1")
def test_live_stored_picture():
    """watch-replay-v1/AC-14: only reads, keeps no picture; its own processes use the local config.json."""
    env = {key: value for key, value in os.environ.items() if key not in ("CAMWATCH_CONFIG", "CAMERA_PASSWORD")}

    def run(*command: str) -> str:
        ended = subprocess.run([sys.executable, *command], cwd=ROOT, env=env, capture_output=True, text=True,
                               timeout=2 * SCRIPT_TIMEOUT_S, creationflags=camera.NO_WINDOW)
        assert ended.returncode == 0, ended.stdout  # one line without an address; stderr is not shown
        return ended.stdout.strip()

    started = time.monotonic()
    line = run("camera.py", "stored", "30")
    assert time.monotonic() - started < 60
    print(line)
    size = run("-c", "import camera; h, w, _ = camera.Camera().picture().shape; print(w, 'x', h)")
    assert f": {size}, " in line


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
