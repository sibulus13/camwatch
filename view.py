"""Live look: a local browser page showing the camera now, with the towels marked the way the watch sees them.

  python view.py      (pythonw view.py: the same without a console)

Lifecycle (one viewer at most, no windows of its own, nothing left running):
  start    binds 127.0.0.1:PORT and opens the page. Port already taken = a viewer is running:
           open the page on it and exit.
  serving  the camera is read only when the page asks for a picture.
  stop     the page's Stop button, or IDLE_S seconds with no request: closing the page ends it that way,
           reloading the page does not.

shortcut: a picture refreshed on request, not video, because wetness changes over minutes;
move to one shared stream (go2rtc) if real video is needed.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
from PIL import Image

from camera import Camera, CameraError, to_grey
from config import CONFIG, ConfigError
from towels import render, wet_in_one_picture, zone_masks
from watch import wet_against_dry

RUN = Path(__file__).resolve().parent / "run"
PORT: int = CONFIG.get("viewer_port", 8765)
IDLE_S = 20  # no request for this long means the page is gone
REQUEST_TIMEOUT_S = 2  # a connection silent for this long is dropped, so it cannot block the page
POLL_S = 1  # how often the viewer looks whether it should end
PAGE_GAP_MS = 1000  # pause between one picture arriving and the next request
MESSAGE_SIZE = (1088, 120)  # width and height of a picture that only carries a message
PAGE = f"""<!doctype html><meta charset="utf-8"><title>camwatch live look</title>
<body style="margin:0;background:#111;color:#eee;font:16px sans-serif;text-align:center">
<button id="stop" style="position:fixed;top:12px;right:12px;padding:10px 18px;font-size:16px">Stop</button>
<a href="/live.jpg" download="camwatch.jpg" style="position:fixed;top:12px;right:110px;padding:10px 18px;font-size:16px;background:#eee;color:#111;text-decoration:none;border-radius:3px">Save picture to share</a>
<img id="v" style="height:100vh;max-width:100vw;object-fit:contain">
<script>
let live = true;
const v = document.getElementById('v');
const next = () => {{ if (live) v.src = '/live.jpg?' + Date.now(); }};
v.onload = () => setTimeout(next, {PAGE_GAP_MS});
v.onerror = () => {{ if (live) document.body.textContent = 'Viewer stopped. Run "python view.py" to start it again.'; }};
document.getElementById('stop').onclick = () => {{
  live = false; navigator.sendBeacon('/stop'); document.body.textContent = 'Stopped.';
}};
next();
</script>"""


def marked_picture(camera: Camera, masks: dict[tuple[int, int], dict[str, np.ndarray]], now: str) -> Image.Image:
    """Grab the camera and mark the towels. `masks` keeps the zone masks of each picture size."""
    state_file = RUN / "state.json"
    phase = json.loads(state_file.read_text(encoding="utf-8"))["phase"] if state_file.exists() else "waiting"
    colour = camera.picture()
    grey = to_grey(colour)
    if grey.shape not in masks:
        masks[grey.shape] = zone_masks(grey.shape)
    zones = masks[grey.shape]
    if phase == "waiting":  # no dry picture yet: judge each towel on its own
        wet = {z: wet_in_one_picture(grey, m) for z, m in zones.items()}
    else:
        wet = wet_against_dry(grey, np.load(RUN / "dry.npy"), zones)
    return render(Image.fromarray(colour.astype(np.uint8)), wet, f"{now}  watch: {phase}")


def snapshot(camera: Camera, masks: dict[tuple[int, int], dict[str, np.ndarray]]) -> bytes:
    """The marked picture as JPEG bytes; when it cannot be made, a picture that says why."""
    now = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
    try:
        picture = marked_picture(camera, masks, now)
    except Exception as e:  # boundary: the page must show any failure, and the viewer must outlive it
        if isinstance(e, CameraError):
            problem = f"camera not reachable: {e}"
        elif isinstance(e, ConfigError):
            problem = f"config problem: {e}"
        else:
            problem = f"no picture: {type(e).__name__}"  # the type only: its text could hold anything
        picture = render(Image.new("RGB", MESSAGE_SIZE), {}, f"{now}  {problem}")
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90)
    return out.getvalue()


class Viewer(HTTPServer):
    allow_reuse_address = os.name != "nt"  # on Windows reuse lets two viewers bind one port; elsewhere a restart needs it
    stopped = False
    last_request = 0.0
    camera: Camera
    masks: dict[tuple[int, int], dict[str, np.ndarray]]

    def handle_error(self, request: object, client_address: object) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):  # the page was closed before its answer: normal
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server: Viewer
    timeout = REQUEST_TIMEOUT_S

    def reply(self, kind: str, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(body)

    def from_own_page(self) -> bool:
        """Whether the request may come from our page or a local program, not from another website. Another
        site could reach us under its own name (DNS rebinding: Host), or make the visitor's browser send a
        request (Sec-Fetch-Site) or open a WebSocket, which may carry only an Origin."""
        port = self.server.server_port
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
        return (
            self.headers.get("Host") in hosts
            and self.headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")
            and self.headers.get("Origin") in (None, *(f"http://{host}" for host in hosts))
        )

    def parse_request(self) -> bool:
        """Refuse foreign requests here, before the method is looked at, so no path or method is missed."""
        if not super().parse_request():
            return False
        if self.from_own_page():
            return True
        self.send_error(403)
        return False

    def do_GET(self) -> None:
        try:
            if self.path == "/":
                self.reply("text/html; charset=utf-8", PAGE.encode("utf-8"))
            elif self.path.partition("?")[0] == "/live.jpg":
                self.reply("image/jpeg", snapshot(self.server.camera, self.server.masks))
            else:
                self.send_error(404)
        finally:  # the idle time counts from the end: a picture can take longer than IDLE_S
            self.server.last_request = time.monotonic()

    def do_POST(self) -> None:
        if self.path == "/stop":
            self.server.stopped = True
            self.reply("text/plain", b"stopped")
        else:
            self.send_error(404)

    def log_message(self, *args: object) -> None:  # pythonw has no console to log to
        pass


def main() -> None:
    try:
        camera = Camera(CONFIG["leak_watch"]["camera"])
    except ConfigError as e:
        raise SystemExit(f"config problem: {e}") from None
    try:
        server = Viewer(("127.0.0.1", PORT), Handler)
    except OSError:  # a viewer already runs: reuse it
        webbrowser.open(f"http://127.0.0.1:{PORT}/")
        return
    server.camera = camera
    server.masks = {}
    server.timeout = POLL_S
    server.last_request = time.monotonic()
    webbrowser.open(f"http://127.0.0.1:{server.server_port}/")
    with server:
        while not server.stopped and time.monotonic() - server.last_request < IDLE_S:
            server.handle_request()


if __name__ == "__main__":
    main()
