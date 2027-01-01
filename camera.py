"""One ICSee / Xiongmai camera as a sensor (picture, sound) and an actuator (light, volume, speaker).

  python camera.py status                 light mode, volume, picture brightness, since when it has recordings
  python camera.py light on|off           the camera's white light
  python camera.py volume <0-100>         speaker volume
  python camera.py beep [seconds]         test tone through the camera speaker
  python camera.py snapshot <out.jpg>     one picture
  python camera.py stored <minutes>       fetch the recorded picture from that many minutes ago (6 to 1440); saves nothing
  python camera.py check                  live pass/fail of light, volume and speaker (makes light and noise)
  (add --camera <name> for a camera other than the first in config.json)

Pictures and sound come over RTSP (port 554); commands go over the control port (DVRIP, 34567).
Every detector and watch in this folder talks to a camera only through the Camera class.
"""
from __future__ import annotations

import argparse
import json
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

import imageio_ffmpeg
import numpy as np
from dvrip import DVRIPCam
from PIL import Image

from config import CONFIG, DEFAULT_RTSP_URL, ConfigError, password, printable, stream_address

CAMERAS: dict[str, dict] = CONFIG["cameras"]  # name -> {"host", "user", optional "rtsp_url"}
FRAMES = 8  # pictures averaged into one, to cut sensor noise
GRAB_TIMEOUT_S = 60
CONTROL_TIMEOUT_S = 10
AUDIO_RATE = 8000  # the camera's microphone and speaker both use 8 kHz G.711 A-law
AUDIO_CHUNK = 320  # 40 ms of sound per packet
LIGHT_ON, LIGHT_OFF = "KeepOpen", "Close"
LIGHT_SETTLE_S = 6  # the picture needs this long to follow a light change
DARK_BRIGHTNESS = 15  # a picture darker than this shows nothing
CHECK_LIGHT_STEP = 20  # brightness the light must add to count as working
CHECK_VOLUME = 80
CHECK_TONE_HZ, CHECK_TONE_SHARE, CHECK_LISTEN_S = 1000, 0.5, 8
BEEP_S, MAX_BEEP_S = 2, 60  # the same default and limit as a rule's beep
OK = 100  # control port's success code
# Windows only: no console flash when started without a console; other systems have no such flag
NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
READ_BYTES, MAX_READS = 65536, 1000  # bounds for skipping the camera's own sound after a play
TALK_CLAIM, TALK_START_STOP, TALK_DATA = 1434, 1430, 1432
PACKET_HEAD = "BB2xII2xHI"
FILE_QUERY, PLAY_CLAIM, PLAY_START_STOP, PLAY_DATA = 1440, 1424, 1420, 1426  # the recordings on the camera's own card
FOUND_CODES, NO_FILE_CODES = (OK, 110, 111), (109, 119)
TIME_FORMAT = DVRIPCam.DATE_FORMAT
STORAGE_QUERY, NO_TIME = 1020, "0000-00-00 00:00:00"  # the time of a partition without a recording
LOOK_BEFORE, LOOK_AFTER = timedelta(minutes=10), timedelta(minutes=1)  # a recording is 5 minutes long
FILE_END_MARGIN = timedelta(seconds=20)  # a start nearer to the file's end may have no keyframe behind it
STORED_FETCH_S, STORED_DECODE_S = 30, 30
STORED_BYTES, MAX_PACKET_BYTES = 600_000, 1_000_000  # about 19 s of video; 300 KB was enough
KEYFRAME_HEAD, KEYFRAME_TIME_AT = b"\x00\x00\x01\xfc", 8
MAX_STAMP_ERROR = timedelta(seconds=30)
STORED_MINUTES = range(6, 1441)  # the file still being recorded is not proven readable


class CameraError(RuntimeError):
    """The camera did not answer or refused: unreachable, wrong password, command rejected.

    The text names the camera and the kind of failure only: a library's own error text can hold the
    password, the stream address or the camera's reply.
    """


def refusal_code(reply: dict) -> str:
    """The camera's refusal code, shown only when it is a number: anything else is text from outside."""
    code = reply.get("Ret")
    return str(code) if type(code) is int else "unknown"


def keyframe_time(video: bytes) -> datetime:
    """When the first keyframe was recorded, from the camera's own head before it; an error without one."""
    (packed,) = struct.unpack_from("<I", video, video.index(KEYFRAME_HEAD) + KEYFRAME_TIME_AT)
    return datetime(2000 + (packed >> 26), packed >> 22 & 15, packed >> 17 & 31, packed >> 12 & 31, packed >> 6 & 63, packed & 63)


class DeadlineSocket(socket.socket):
    """A connection whose waits, the library's own included, all end at one moment; `recv` returns all it was asked for."""

    def __init__(self, seconds: float) -> None:
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self._end = time.monotonic() + seconds

    def _limit_wait(self) -> None:
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        self.settimeout(min(CONTROL_TIMEOUT_S, left))

    def connect(self, address: tuple[str, int]) -> None:
        self._limit_wait()
        super().connect(address)

    def sendall(self, data: bytes) -> None:
        self._limit_wait()
        super().sendall(data)

    def recv(self, size: int) -> bytes:
        if size > MAX_PACKET_BYTES:
            raise ValueError("oversized packet")
        data = bytearray()
        while len(data) < size:
            self._limit_wait()
            part = super().recv(size - len(data))
            if not part:
                raise ConnectionError("closed by the camera")
            data += part
        return bytes(data)


def to_grey(rgb: np.ndarray) -> np.ndarray:
    """Brightness of a colour picture (the standard luma weights)."""
    return rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)


def to_alaw(pcm: np.ndarray) -> bytes:
    """16-bit sound as G.711 A-law bytes, the format the camera speaker takes."""
    x = pcm.astype(np.int32) >> 3
    ax = np.minimum(np.abs(x), 4095)
    exp = np.where(ax < 32, 0, np.floor(np.log2(np.maximum(ax, 1))).astype(np.int32) - 4)
    mant = np.where(ax < 32, ax >> 1, (ax >> np.maximum(exp, 1)) & 0x0F)
    return ((((exp << 4) | mant) | np.where(x >= 0, 0x80, 0)) ^ 0x55).astype(np.uint8).tobytes()


def tone(hz: float, seconds: float, loudness: float = 0.4) -> np.ndarray:
    """A plain test tone as 16-bit sound at the camera's rate."""
    t = np.arange(int(seconds * AUDIO_RATE)) / AUDIO_RATE
    return (np.sin(2 * np.pi * hz * t) * loudness * 32767).astype(np.int16)


def tone_share(pcm: np.ndarray, hz: float) -> float:
    """Largest share of sound energy at `hz` in any half second: near 1 when that tone is playing."""
    window, best = AUDIO_RATE // 2, 0.0
    for i in range(0, len(pcm) - window + 1, window // 2):
        spectrum = np.abs(np.fft.rfft(pcm[i:i + window].astype(np.float32))) ** 2
        k = int(hz * window / AUDIO_RATE)
        best = max(best, float(spectrum[k - 3:k + 4].sum() / max(spectrum[1:].sum(), 1.0)))
    return best


class Camera:
    def __init__(self, name: str = next(iter(CAMERAS))) -> None:
        entry = CAMERAS[name]
        self.name, self.ip, self.user = name, entry["host"], entry.get("user", "admin")
        self.password = password(CONFIG)
        self.rtsp_url = stream_address(entry.get("rtsp_url", DEFAULT_RTSP_URL), self.ip, self.user, self.password)
        self.label = printable(name)  # the name as error texts show it

    # --- sensor -------------------------------------------------------------------------------

    def _ffmpeg(self, args: list[str], timeout: float, source: list[str] | None = None) -> subprocess.CompletedProcess:
        """Run ffmpeg on `source` (input arguments), by default the live stream."""
        try:
            return subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-y", *(source or ["-rtsp_transport", "tcp", "-i", self.rtsp_url]), *args],
                capture_output=True, timeout=timeout,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise CameraError(f"{self.label}: no {'picture' if source else 'stream'} within {timeout} s") from None
        except Exception as e:  # boundary: ffmpeg missing or not startable; the error can hold its arguments
            raise CameraError(f"{self.label}: ffmpeg did not run ({type(e).__name__})") from None

    def _average(self, tmp: str, timeout: float, source: list[str] | None = None) -> np.ndarray:
        """Up to FRAMES pictures of the source, written to the folder `tmp` and averaged into one."""
        r = self._ffmpeg(["-frames:v", str(FRAMES), "-q:v", "2", f"{tmp}/f%02d.jpg"], timeout, source)
        files = sorted(Path(tmp).glob("f*.jpg"))
        if r.returncode or not files:
            raise CameraError(f"{self.label}: picture grab failed (ffmpeg exit {r.returncode})")
        frames = []
        for file in files:
            with Image.open(file) as frame:  # closed before the folder goes: Windows cannot delete an open file
                frames.append(np.asarray(frame.convert("RGB"), dtype=np.float32))
        return np.mean(frames, axis=0)

    def picture(self) -> np.ndarray:
        """FRAMES pictures averaged into one colour float image (black and white at night: infrared)."""
        try:
            with tempfile.TemporaryDirectory() as tmp:
                return self._average(tmp, GRAB_TIMEOUT_S)
        except CameraError:
            raise
        except Exception as e:  # boundary: damaged frames fail in many ways inside the image library
            raise CameraError(f"{self.label}: picture could not be read ({type(e).__name__})") from None

    def listen(self, seconds: float) -> np.ndarray:
        """The microphone for this long, as 16-bit sound at AUDIO_RATE."""
        r = self._ffmpeg(["-t", str(seconds), "-vn", "-f", "s16le", "-ar", str(AUDIO_RATE), "-ac", "1", "-"],
                         seconds + GRAB_TIMEOUT_S)
        if r.returncode or not r.stdout:
            raise CameraError(f"{self.label}: no sound from the microphone (ffmpeg exit {r.returncode})")
        if len(r.stdout) % np.dtype(np.int16).itemsize:
            raise CameraError(f"{self.label}: sound from the microphone was cut off mid-sample")
        return np.frombuffer(r.stdout, dtype=np.int16)

    def stored_picture(self, at: datetime) -> np.ndarray | None:
        """The picture recorded within a minute of `at` (local PC time, no zone), like `picture()`.

        None: the camera has no recording of that moment. Only reads; blocks for at most 60 s.
        """
        try:
            found = self._fetch_stored(at)
            if found is None:
                return None
            video, start = found
            if abs(keyframe_time(video) - start) > MAX_STAMP_ERROR:
                raise CameraError(f"{self.label}: the camera sent a recording of another time")
            with tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / "stored.h264"
                file.write_bytes(video)
                return self._average(tmp, STORED_DECODE_S, ["-f", "h264", "-i", str(file)])
        except CameraError:
            raise
        except Exception as e:  # boundary: bytes that hold no keyframe, no real time or no readable picture
            raise CameraError(f"{self.label}: stored picture could not be read ({type(e).__name__})") from None

    def _fetch_stored(self, at: datetime) -> tuple[bytes, datetime] | None:
        """About 19 s of recorded video from `at` on, and the start that was asked for on the camera's clock."""
        with DeadlineSocket(STORED_FETCH_S) as link, self._control(link) as cam:
            camera_now = cam.get_time()
            moment = at - (datetime.now() - camera_now)
            reply = cam.send(FILE_QUERY, {"Name": "OPFileQuery", "OPFileQuery": {
                "BeginTime": (moment - LOOK_BEFORE).strftime(TIME_FORMAT), "EndTime": (moment + LOOK_AFTER).strftime(TIME_FORMAT),
                "Channel": 0, "DriverTypeMask": "0x0000FFFF", "Event": "*", "StreamType": "0x00000000", "Type": "h264"}})
            if reply.get("Ret") in NO_FILE_CODES:
                return None
            if reply.get("Ret") not in FOUND_CODES:
                raise CameraError(f"{self.label}: list of recordings refused (code {refusal_code(reply)})")
            spans = [(datetime.strptime(file["BeginTime"], TIME_FORMAT), datetime.strptime(file["EndTime"], TIME_FORMAT),
                      file["FileName"]) for file in reply.get("OPFileQuery") or []]
            fitting = [span for span in spans if span[0] <= moment < span[1]]
            if not fitting:
                return None
            begin, end, name = max(fitting)
            start = max(begin, min(moment, end - FILE_END_MARGIN)).replace(microsecond=0)

            def request(action: str) -> dict:
                return {"Name": "OPPlayBack", "SessionID": f"0x{cam.session:08X}", "OPPlayBack": {
                    "Action": action, "StartTime": start.strftime(TIME_FORMAT), "EndTime": end.strftime(TIME_FORMAT),
                    "Parameter": {"FileName": name, "PlayMode": "ByName", "StreamType": 0, "TransMode": "TCP", "Value": 0,
                                  "Channel": 0}}}

            claim = cam.send(PLAY_CLAIM, request("Claim"))
            if claim.get("Ret") != OK:
                raise CameraError(f"{self.label}: recording refused (code {refusal_code(claim)})")
            cam.send(PLAY_START_STOP, request("DownloadStart"), wait_response=False)
            video = bytearray()
            while len(video) < STORED_BYTES:
                *_, code, size = struct.unpack(PACKET_HEAD, link.recv(struct.calcsize(PACKET_HEAD)))
                body = link.recv(size)
                if code != PLAY_DATA:
                    continue
                if not body:  # the end of the file
                    break
                video += body
            with suppress(OSError):  # the bytes are here and the connection closes next
                cam.send(PLAY_START_STOP, request("DownloadStop"), wait_response=False)
            return bytes(video), start

    def recorded_since(self) -> datetime | None:
        """Start of the oldest recording on the card (local PC time, no zone); newer time can still be missing.

        None: the camera has no storage or nothing on it. Only reads; one more try after an error, 30 s for both.
        """
        end = time.monotonic() + STORED_FETCH_S
        try:
            return self._oldest_recording(STORED_FETCH_S)
        except CameraError:
            return self._oldest_recording(end - time.monotonic())

    def _oldest_recording(self, seconds: float) -> datetime | None:
        with DeadlineSocket(seconds) as link, self._control(link) as cam:
            camera_now = cam.get_time()
            behind = datetime.now() - camera_now
            reply = cam.send(STORAGE_QUERY, {"Name": "StorageInfo", "SessionID": f"0x{cam.session:08X}"})
            if reply.get("Ret") != OK:
                raise CameraError(f"{self.label}: storage information refused (code {refusal_code(reply)})")
            partitions = [(int(part["TotalSpace"], 16), part["OldStartTime"])
                          for disk in reply["StorageInfo"] or [] for part in disk["Partition"]]
            size, oldest = max(partitions, default=(0, NO_TIME))
            if not size or oldest == NO_TIME:
                return None
            since = datetime.strptime(oldest, TIME_FORMAT)
            if since > camera_now:
                raise CameraError(f"{self.label}: oldest recording is in the future")
            return since + behind

    # --- actuator -----------------------------------------------------------------------------

    @contextmanager
    def _control(self, link: DeadlineSocket | None = None) -> Iterator[DVRIPCam]:
        """A logged-in control connection; over `link` when given, else over a socket of the library's own."""
        try:
            with closing(DVRIPCam(self.ip, user=self.user, password=self.password)) as cam:
                cam.timeout = CONTROL_TIMEOUT_S
                if link:  # in place of the library's connect(), which has no time limit and hides lost connections
                    link.connect((cam.ip, cam.port))
                    cam.socket, cam.socket_send, cam.socket_recv = link, link.sendall, link.recv
                    # one keep-alive, as at every login, but never the library's timer: it would read and send on this
                    # connection beside the caller, and a wait of its own for the library's lock has no time limit
                    cam.keep_alive = lambda: cam.send(
                        cam.QCODES["KeepAlive"], {"Name": "KeepAlive", "SessionID": f"0x{cam.session:08X}"})
                if not cam.login():
                    raise CameraError(f"{self.label}: control port refused the login")
                yield cam
        except CameraError:
            raise
        except Exception as e:  # boundary: network away, or a reply the library or the caller could not use
            raise CameraError(f"{self.label}: control port failed ({type(e).__name__})") from None

    def _setting(self, name: str, field: str, kind: type, change: dict | None = None) -> str | int:
        """Read one field of a setting; with `change`, write it merged over the current value and read it back."""
        with self._control() as cam:
            value = cam.get_info(name)
            current = value[0] if isinstance(value, list) else value
            if change:
                new = {**current, **change}
                reply = cam.set_info(name, [new] if isinstance(value, list) else new)
                if reply.get("Ret") != OK:
                    raise CameraError(f"{self.label}: {name} refused (code {refusal_code(reply)})")
                value = cam.get_info(name)
                current = value[0] if isinstance(value, list) else value
            if type(current[field]) is not kind:
                raise CameraError(f"{self.label}: {name} came back in an unexpected shape")
            return current[field]

    def light(self, on: bool | None = None) -> bool:
        """The white light; with `on`, switch it. Returns whether it is on."""
        change = None if on is None else {"WorkMode": LIGHT_ON if on else LIGHT_OFF}
        return self._setting("Camera.WhiteLight", "WorkMode", str, change) != LIGHT_OFF

    def volume(self, level: int | None = None) -> int:
        """Speaker volume 0-100; with `level`, set it. Returns the volume the camera reports."""
        change = None if level is None else {"LeftVolume": level, "RightVolume": level}
        return self._setting("fVideo.Volume", "LeftVolume", int, change)

    def play(self, pcm: np.ndarray) -> None:
        """16-bit sound at AUDIO_RATE through the camera speaker (blocks for its length)."""
        fmt = {"BitRate": 0, "EncodeType": "G711_ALAW", "SampleBit": 8, "SampleRate": 8}
        audio = to_alaw(pcm)
        with self._control() as cam:
            def request(action: str) -> dict:
                return {"Name": "OPTalk", "SessionID": f"0x{cam.session:08X}",
                        "OPTalk": {"Action": action, "AudioFormat": fmt}}

            def talk(action: str) -> bytes:
                return json.dumps(request(action)).encode() + b"\x0a\x00"

            claim = cam.send(TALK_CLAIM, request("Claim")) or {}
            if claim.get("Ret") != OK:
                raise CameraError(f"{self.label}: speaker refused (code {refusal_code(claim)})")
            if cam.alive:  # the library's keep-alive would read and send on this connection during the sound
                cam.alive.cancel()

            def ended() -> bool:
                """Whether the camera closed the connection: skip the sound it sent, then look for the end."""
                cam.socket.setblocking(False)
                try:
                    return any(not cam.socket.recv(READ_BYTES) for _ in range(MAX_READS))
                except BlockingIOError:  # nothing more to read, still connected
                    return False
                finally:
                    cam.socket.settimeout(CONTROL_TIMEOUT_S)

            def raw(code: int, payload: bytes) -> None:
                # after Claim the camera streams its own sound on this connection, so replies are not read;
                # sent on the socket itself, because the library's socket_send hides a lost connection
                cam.socket.sendall(struct.pack(PACKET_HEAD, 255, 0, cam.session, cam.packet_count, code, len(payload)) + payload)

            raw(TALK_START_STOP, talk("Start"))
            for i in range(0, len(audio), AUDIO_CHUNK):
                chunk = audio[i:i + AUDIO_CHUNK]
                raw(TALK_DATA, bytes([0, 0, 1, 0xFA, 0x0E, 0x02]) + struct.pack("<H", len(chunk)) + chunk)
                time.sleep(AUDIO_CHUNK / AUDIO_RATE)
            if ended():  # the last sends into a closed connection still succeed
                raise CameraError(f"{self.label}: connection lost while playing")
            raw(TALK_START_STOP, talk("Stop"))

    def check(self) -> bool:
        """Live pass/fail of every actuator, judged on the camera's own picture and microphone.

        Switches the light off and on, changes the volume and plays a 3-second tone, then puts
        the light and volume back as they were.
        """
        light_was, volume_was = self.light(), self.volume()
        try:
            levels = {}
            for on in (False, True):
                self.light(on)
                time.sleep(LIGHT_SETTLE_S)
                levels[on] = float(to_grey(self.picture()).mean())
            light_ok = levels[True] - levels[False] > CHECK_LIGHT_STEP
            print(f"{'PASS' if light_ok else 'FAIL'} light: picture brightness {levels[False]:.0f} off, {levels[True]:.0f} on")

            read_back = self.volume(CHECK_VOLUME)  # stays set for the tone, so a muted speaker is still tested
            volume_ok = read_back == CHECK_VOLUME
            print(f"{'PASS' if volume_ok else 'FAIL'} volume: set {CHECK_VOLUME}, camera reports {read_back}")

            heard: list[np.ndarray] = []
            ear = threading.Thread(target=lambda: heard.append(self.listen(CHECK_LISTEN_S)))
            ear.start()
            time.sleep(CHECK_LISTEN_S / 2 - 1)  # the stream needs a moment to open before the tone starts
            self.play(tone(CHECK_TONE_HZ, 3))
            ear.join(CHECK_LISTEN_S + GRAB_TIMEOUT_S)
            share = tone_share(heard[0], CHECK_TONE_HZ) if heard else 0.0
            sound_ok = share > CHECK_TONE_SHARE
            print(f"{'PASS' if sound_ok else 'FAIL'} speaker: {share:.0%} of the microphone's sound was the {CHECK_TONE_HZ} Hz tone")
        finally:  # put the camera back even when a step failed partway
            self.light(light_was)
            print(f"restored: light {'on' if light_was else 'off'}, volume {self.volume(volume_was)}")
        return light_ok and volume_ok and sound_ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--camera", default=next(iter(CAMERAS)), choices=list(CAMERAS))
    ap.add_argument("command", choices=["status", "light", "volume", "beep", "snapshot", "stored", "check"])
    ap.add_argument("value", nargs="?")
    args = ap.parse_args()
    if args.command == "light" and args.value not in ("on", "off"):
        ap.error("light needs on or off")
    if args.command == "volume" and not (args.value or "").isdigit():
        ap.error("volume needs a number from 0 to 100")
    if args.command == "snapshot" and not args.value:
        ap.error("snapshot needs a file name")
    if args.command == "stored" and args.value not in map(str, STORED_MINUTES):
        ap.error(f"stored needs a whole number of minutes from {STORED_MINUTES[0]} to {STORED_MINUTES[-1]}")
    if args.command == "beep":
        try:
            seconds = float(args.value or BEEP_S)
        except ValueError:
            seconds = 0.0
        if not 0 < seconds <= MAX_BEEP_S:  # also refuses nan
            ap.error(f"beep needs a number of seconds over 0 and at most {MAX_BEEP_S}")
    try:
        cam = Camera(args.camera)
        if args.command == "status":
            print(f"{cam.label} ({cam.ip}): light {'on' if cam.light() else 'off'}, volume {cam.volume()}, "
                  f"picture brightness {to_grey(cam.picture()).mean():.0f} (under {DARK_BRIGHTNESS} = dark)")
            since = cam.recorded_since()
            print(f"recordings since {since:%Y-%m-%d %H:%M}" if since else "no recordings")
        elif args.command == "light":
            on = cam.light(args.value == "on")
            time.sleep(LIGHT_SETTLE_S)
            print(f"light {'on' if on else 'off'}; picture brightness now {to_grey(cam.picture()).mean():.0f}")
        elif args.command == "volume":
            print("volume", cam.volume(int(args.value)))
        elif args.command == "beep":
            cam.play(tone(1000, seconds))
            print("played")
        elif args.command == "check":
            return 0 if cam.check() else 1
        elif args.command == "snapshot":
            Image.fromarray(cam.picture().astype(np.uint8)).save(args.value)
            print("saved", args.value)
        elif args.command == "stored":
            at, started = datetime.now() - timedelta(minutes=int(args.value)), time.monotonic()
            picture = cam.stored_picture(at)
            if picture is None:
                print(f"no recording of {at:%Y-%m-%d %H:%M}")
                return 1
            height, width, _ = picture.shape
            print(f"{at:%Y-%m-%d %H:%M}: {width} x {height}, brightness {to_grey(picture).mean():.0f}, "
                  f"{time.monotonic() - started:.1f} s")
    except (CameraError, ConfigError) as e:
        print("failed:", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
