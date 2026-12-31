"""Tests run on the example config and a fake password: no camera, no network beyond loopback."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["CAMWATCH_CONFIG"] = str(ROOT / "config.example.json")
os.environ["CAMERA_PASSWORD"] = "test-password"
sys.path.insert(0, str(ROOT))  # the modules are plain scripts in the repo root, not an installed package
