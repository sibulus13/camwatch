"""camwatch-v1/AC-15: nothing personal in the files git would publish, and a README that names the limits.

Every forbidden sample below is built from parts, so this file passes its own scan.
"""
from __future__ import annotations

import ipaddress
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GIT_TIMEOUT_S = 30
CACHES = {"__pycache__", ".pytest_cache"}  # made by running the tests, never published

ALLOWED_ADDRESS = "192.168.0.50"  # the made-up camera in config.example.json
PRIVATE_NETWORKS = [ipaddress.ip_network(n) for n in (
    "10.0.0" ".0/8", "172.16.0" ".0/12", "192.168.0" ".0/16", "169.254.0" ".0/16", "100.64.0" ".0/10")]
IPV4 = re.compile(r"(?<!\d)(?<!\d\.)\d{1,3}(?:\.\d{1,3}){3}(?!\d|\.\d)")

ESCAPED = r"(?<=\\[nrt])|(?<=\?\\)"  # right after an escaped line break or tab in source code, or a \\?\ prefix
TEXT_KINDS = {
    "drive path": re.compile(
        rf"(?:(?<![A-Za-z\\])|{ESCAPED})[A-Za-z]:(?![\\/]+Program Files\b)[\\/]"
        rf"|(?:(?<![\w./\\~<>)}}\]*-])|{ESCAPED})/[A-Za-z]/"),
    "home folder": re.compile(r"[\\/](?:home|Users)[\\/]+[\w.-]"),
    "WSL drive mount": re.compile(r"/mnt/[A-Za-z](?![\w-])"),
    "network share": re.compile(
        r"(?<![\w:\\.)}\]])(?:\\\\){1,2}\w[\w.$-]*\\{1,2}[\w$]"
        r"|(?<![\w:/\\.)}\]*])//\w[\w.$-]*/[\w$]"),
    "email address": re.compile(r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}"),
    "private address": re.compile(r"(?<![\w:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):(?:[0-9a-f]{1,4})?:", re.I),
}

MEDIA_SUFFIXES = set(
    ".jpg .jpeg .jfif .png .gif .bmp .webp .tif .tiff .ico .heic .heif .avif .svg "
    ".mp4 .m4v .mov .avi .mkv .webm .mpg .mpeg .wmv .flv .3gp .h264 .h265 "
    ".wav .mp3 .m4a .aac .ogg .oga .opus .flac .wma .aiff .aif .amr .au .pcm .npy .npz".split())
MEDIA_BYTES = re.compile(
    rb"\xff\xd8\xff|\x89PNG|GIF8[79]a|BM.{4}\0{4}|RIFF.{4}(?:WEBP|WAVE|AVI )|II\*\0|MM\0\*|\0\0\x01\0|.{4}ftyp"
    rb"|\x1a\x45\xdf\xa3|\0\0\x01[\xb3\xba]|FLV\x01|ID3[\x02-\x04]|\xff[\xe2-\xfb]|OggS|fLaC|FORM.{4}AIF|#!AMR|\x93NUMPY", re.S)


def is_private(address: str) -> bool:
    """Whether four dotted numbers are an address on a private network, other than the allowed one."""
    parts = [int(part) for part in address.split(".")]
    if address == ALLOWED_ADDRESS or max(parts) > 255:
        return False
    return any(ipaddress.ip_address(bytes(parts)) in network for network in PRIVATE_NETWORKS)


def problems(name: str, data: bytes) -> list[str]:
    """Every forbidden thing in one file, as `name:line: kind` or `name: kind`. The found text itself is not repeated."""
    if Path(name).suffix.lower() in MEDIA_SUFFIXES or MEDIA_BYTES.match(data):
        return [f"{name}: media file"]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [f"{name}: not UTF-8 text"]
    if "\0" in text:  # UTF-16 without a mark decodes as UTF-8 and would hide everything from the patterns
        return [f"{name}: not UTF-8 text"]
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        kinds = {kind for kind, pattern in TEXT_KINDS.items() if pattern.search(line)}
        if any(is_private(address) for address in IPV4.findall(line)):
            kinds.add("private address")
        found += [f"{name}:{number}: {kind}" for kind in sorted(kinds)]
    return found


def published_files() -> list[Path]:
    """What git would publish from ROOT; every file in the folder when ROOT is not a git checkout."""
    if (ROOT / ".git").exists():
        listed = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"], cwd=ROOT,
                                capture_output=True, check=True, timeout=GIT_TIMEOUT_S).stdout
        paths = {ROOT / name for name in listed.decode("utf-8").split("\0") if name}
    else:
        paths = {p for p in ROOT.rglob("*") if not CACHES & set(p.relative_to(ROOT).parts)}
    return sorted(p for p in paths if p.is_file())


def section(title: str) -> str:
    """The text of one `## title` section of the README."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    return readme.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


BACK = chr(92)
AT = chr(64)

TEXT_SAMPLES = {
    "drive path, slash": ("drive path", "see D" + ":/work/x"),
    "drive path, backslash": ("drive path", "see d" + ":" + BACK + "work"),
    "drive path, doubled backslash": ("drive path", '"D' + ":" + BACK * 2 + 'work"'),
    "drive path, after an escaped line break": ("drive path", '"a' + BACK + "nD" + ':/work"'),
    "drive path, long form": ("drive path", BACK * 2 + "?" + BACK + "D" + ":" + BACK + "work"),
    "drive path, Git Bash": ("drive path", "cd " + "/d" + "/work"),
    "drive path, after a Program Files path": (
        "drive path", '"C' + ":" + BACK + 'Program Files" "D' + ":" + BACK + 'work"'),
    "home folder, Linux": ("home folder", "/home" + "/sam/x"),
    "home folder, macOS": ("home folder", "/Users" + "/sam"),
    "WSL drive mount": ("WSL drive mount", "bash /mnt/" + "d/work/x.sh"),
    "network share": ("network share", BACK * 2 + "nas" + BACK + "media"),
    "network share, doubled backslash": ("network share", '"' + BACK * 4 + "nas" + BACK * 2 + 'media"'),
    "network share, slash": ("network share", "open /" + "/nas/media"),
    "email address": ("email address", "sam.b+c" + AT + "example.org"),
    "10/8": ("private address", "10" + ".1.2.3"),
    "172.16/12": ("private address", "172" + ".31.0.1:80"),
    "192.168/16": ("private address", "http://192" + ".168.1.7/"),
    "neighbour of the allowed address": ("private address", ALLOWED_ADDRESS[:-1] + "1"),
    "169.254/16": ("private address", "169" + ".254.9.9"),
    "100.64/10": ("private address", "100" + ".64.0.1"),
    "IPv6 unique-local": ("private address", "[fd" + "12:3456::1]"),
    "IPv6 unique-local, written in full": ("private address", "fc" + "00:1:2:3:4:5:6:7"),
    "IPv6 link-local": ("private address", "fe" + "80::1"),
}

FILE_SAMPLES = {
    "picture by extension": ("a/b.JPG", b"text", "media file"),
    "video by extension": ("b.mp4", b"text", "media file"),
    "sound by extension": ("b.wav", b"text", "media file"),
    "array by extension": ("b.npy", b"text", "media file"),
    "JPEG bytes": ("notes.md", b"\xff\xd8\xff\xe0", "media file"),
    "PNG bytes": ("notes.md", b"\x89PNG\r\n\x1a\n", "media file"),
    "GIF bytes": ("notes.md", b"GIF89a", "media file"),
    "BMP bytes": ("notes.md", b"BM\x36\x00\x00\x00\x00\x00\x00\x00", "media file"),
    "WebP, WAV and AVI bytes": ("notes.md", b"RIFF\x04\x00\x00\x00WAVE", "media file"),
    "MP4 bytes": ("notes.md", b"\x00\x00\x00\x18ftypisom", "media file"),
    "Matroska bytes": ("notes.md", b"\x1a\x45\xdf\xa3", "media file"),
    "MP3 bytes": ("notes.md", b"ID3\x04", "media file"),
    "Ogg bytes": ("notes.md", b"OggS\x00", "media file"),
    "FLAC bytes": ("notes.md", b"fLaC\x00", "media file"),
    "NumPy bytes": ("notes.md", b"\x93NUMPY\x01", "media file"),
    "text that is not UTF-8": ("notes.md", b"caf\xe9", "not UTF-8 text"),
    "UTF-16 text without a mark": ("notes.md", "plain".encode("utf-16-le"), "not UTF-8 text"),
}

HARMLESS = [
    "pillow==10.4.0 and 1.10.0.0.1",
    f'"host": "{ALLOWED_ADDRESS}"',
    "C" + ":" + BACK + "Program Files" + BACK + "nodejs, C" + ":/Program Files (x86)/x",
    '"C' + ":" + BACK * 2 + "Program Files" + BACK * 2 + "nodejs" + BACK * 2 + 'node.exe"',
    "https://example.org/a/b and rtsp://{host}:554/x, on http://127.0.0.1:8765/",
    "Copyright (c) 2026 some-account, on 8.8.8.8, at 12:30:00",
    r"a pattern such as \d\d:\d\d or [\w:\\]",
    "/home/<name>, /mnt/<drive>/x, light on|off, a/b/c, <br/>",
]


def test_published_files_hold_nothing_personal():
    """camwatch-v1/AC-15, robot-meet-v1/AC-6"""
    paths = published_files()
    assert ROOT / "README.md" in paths
    found = [p for path in paths for p in problems(path.relative_to(ROOT).as_posix(), path.read_bytes())]
    assert not found, "\n" + "\n".join(found)


@pytest.mark.parametrize("name, data, kind", [
    *(pytest.param("notes.md", f"first line\n{text}\n".encode(), kind, id=label)
      for label, (kind, text) in TEXT_SAMPLES.items()),
    *(pytest.param(*sample, id=label) for label, sample in FILE_SAMPLES.items()),
])
def test_the_check_reports_each_planted_sample(name, data, kind):
    """camwatch-v1/AC-15"""
    where = "notes.md:2" if data.startswith(b"first line\n") else name
    assert problems(name, data) == [f"{where}: {kind}"]


@pytest.mark.parametrize("text", HARMLESS)
def test_the_check_accepts_harmless_text(text):
    """camwatch-v1/AC-15"""
    assert problems("notes.md", text.encode()) == []


def test_outside_a_checkout_every_file_but_the_caches_is_scanned(tmp_path, monkeypatch):
    """camwatch-v1/AC-15"""
    for name in ("a.md", "run/b.txt", "tests/__pycache__/c.pyc", ".pytest_cache/d"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    assert published_files() == [tmp_path / "a.md", tmp_path / "run/b.txt"]


def test_quick_start_copies_the_env_example():
    """camwatch-v1/AC-15"""
    quick_start = section("Quick start")
    assert "copy .env.example to .env and edit it" in quick_start.replace("`", "")
    assert "echo" not in quick_start


@pytest.mark.parametrize("words", [("viewer", "port"), ("light", "never off"), ("two copies", "rules.py")])
def test_readme_names_the_known_limits(words):
    """camwatch-v1/AC-15"""
    lines = section("Limits").splitlines()
    assert any(all(word in line for word in words) for line in lines)
