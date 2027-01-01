from __future__ import annotations

import http.client
import subprocess
import threading

import numpy as np
import pytest

import camera
import config
import rules
import scan
import towels
import view
import watch

SQUARE = [(0, 0), (40, 0), (40, 40), (0, 40)]


def half_dark() -> tuple[np.ndarray, np.ndarray]:
    grey = np.full((40, 40), 200, dtype=np.float32)
    grey[:20] = 120
    return grey, np.ones((40, 40), dtype=bool)


def test_uniform_paper_reads_dry():
    grey = np.full((40, 40), 200, dtype=np.float32)
    assert towels.wet_pixels(grey, np.ones((40, 40), dtype=bool), 200).sum() == 0


def test_darkened_half_reads_wet():
    grey, mask = half_dark()
    assert towels.wet_pixels(grey, mask, 200).sum() == 800


def test_sections_report_where_the_wet_part_is():
    grey, mask = half_dark()
    shares = towels.section_shares(towels.wet_pixels(grey, mask, 200), SQUARE)
    assert shares[0][0] == 1.0
    assert shares[towels.SECTIONS - 1][0] == 0.0


def test_evenly_dimmer_towel_is_not_wet_in_one_picture():
    grey = np.full((40, 40), 130, dtype=np.float32)  # same paper, weaker light
    assert towels.wet_in_one_picture(grey, np.ones((40, 40), dtype=bool)).sum() == 0


def test_edge_section_names_its_edge_with_the_site_hint():
    assert watch.edge_of(1, 0, {"left": "toward the door"}) == "left edge (toward the door)"


def test_inner_section_is_not_an_edge():
    assert watch.edge_of(1, 1, {}).startswith("the middle")


def test_section_must_be_wet_twice_to_count_as_first():
    dry = [[0.0] * towels.SECTIONS for _ in range(towels.SECTIONS)]
    soaked = [row[:] for row in dry]
    soaked[3][0] = 0.9
    assert scan._wettest_section(soaked, dry) is None
    assert scan._wettest_section(soaked, soaked) == (3, 0)


def test_wet_against_dry_ignores_a_room_that_got_brighter():
    dry = np.full((400, 800), 150, dtype=np.float32)
    masks = {"A": towels.polygon_mask(dry.shape, [(10, 310), (60, 310), (60, 360), (10, 360)])}
    assert watch.wet_against_dry(dry * 1.3, dry, masks)["A"].sum() == 0


def test_sound_encodes_to_standard_alaw():
    assert camera.to_alaw(np.array([0, 32767, -32768], dtype=np.int16)) == bytes([0xD5, 0xAA, 0x2A])


def test_tone_share_hears_its_own_tone_only():
    assert camera.tone_share(camera.tone(1000, 1), 1000) > 0.9
    assert camera.tone_share(camera.tone(300, 1), 1000) < 0.1


def test_password_comes_from_the_env_file_when_not_in_the_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("CAMERA_PASSWORD")
    (tmp_path / ".env").write_text('OTHER=1\nCAMERA_PASSWORD="from-file"\n', encoding="utf-8")
    assert config.password({"_dir": str(tmp_path)}) == "from-file"


def test_missing_password_is_a_named_error(tmp_path, monkeypatch):
    monkeypatch.delenv("CAMERA_PASSWORD")
    with pytest.raises(config.ConfigError):
        config.password({"_dir": str(tmp_path)})


def test_camera_errors_never_carry_the_password(monkeypatch):
    def stream_times_out(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])  # the command holds the stream address

    monkeypatch.setattr(camera.subprocess, "run", stream_times_out)
    with pytest.raises(camera.CameraError) as failure:
        camera.Camera().picture()
    assert "test-password" not in str(failure.value)


class FakeCamera:
    name = "garage"

    def __init__(self, *args: object) -> None:
        self.light_calls: list[bool] = []

    def listen(self, seconds: float) -> np.ndarray:
        return np.full(100, 5000, dtype=np.int16)

    def light(self, on: bool) -> bool:
        self.light_calls.append(on)
        return on


def noise_rule(threshold: int) -> dict:
    return {"name": "noise", "camera": "garage", "when": {"input": "sound_level", "above": threshold},
            "then": [{"do": "light", "on": True}]}


def run_once_with_fake_camera(monkeypatch, rule: dict) -> FakeCamera:
    fake = FakeCamera()
    monkeypatch.setattr(rules, "Camera", lambda name: fake)
    rules.run([rule], once=True)
    return fake


def test_rule_runs_its_output_when_the_input_passes_the_condition(monkeypatch):
    assert run_once_with_fake_camera(monkeypatch, noise_rule(2000)).light_calls == [True]


def test_rule_does_nothing_when_the_input_stays_under_the_condition(monkeypatch):
    assert run_once_with_fake_camera(monkeypatch, noise_rule(9000)).light_calls == []


def test_rule_stays_quiet_during_its_cooldown():
    assert not rules.due({"cooldown_s": 300}, last_fired=1000.0, now=1100.0)
    assert rules.due({"cooldown_s": 300}, last_fired=1000.0, now=1300.0)


def test_below_condition_matches_only_smaller_readings():
    assert rules.matches({"below": 15}, 3.0)
    assert not rules.matches({"below": 15}, 120.0)


def test_rule_with_an_unknown_output_is_refused_before_running():
    rule = {**noise_rule(1), "then": [{"do": "open_the_door"}]}
    with pytest.raises(config.ConfigError, match="open_the_door"):
        rules.check_rule(rule, {"garage": {}})


def test_example_config_rules_are_valid():
    for rule in config.CONFIG["rules"]:
        rules.check_rule(rule, config.CONFIG["cameras"])


@pytest.fixture
def viewer():
    server = view.Viewer(("127.0.0.1", 0), view.Handler)  # port 0: any free port
    thread = threading.Thread(target=server.handle_request)
    thread.start()
    yield server
    thread.join(5)
    server.server_close()


def status_for_host(server: view.Viewer, host: str) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    connection.request("GET", "/", headers={"Host": host})
    return connection.getresponse().status


def test_viewer_serves_its_own_address(viewer):
    assert status_for_host(viewer, f"127.0.0.1:{viewer.server_port}") == 200


def test_viewer_refuses_a_request_under_another_sites_name(viewer):
    assert status_for_host(viewer, "evil.example") == 403
