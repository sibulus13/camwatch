"""notify.v1: `alert` in notify.py. `publish` is replaced in every test, so nothing is ever sent."""
from __future__ import annotations

import pytest

import notify


@pytest.fixture(autouse=True)
def published(monkeypatch) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(notify, "publish", sent.append)
    return sent


@pytest.mark.parametrize("loud, severity", [(True, "critical"), (False, "info")])
def test_loud_sets_the_severity_and_success_returns_none(published, loud, severity):
    """camwatch-v1 notify.v1"""
    assert notify.alert("Noise heard", "Loud in the garage.", "noise-1", loud) is None
    assert [sent["severity"] for sent in published] == [severity]


@pytest.mark.parametrize("error", [OSError("the spool folder is missing"), ValueError("refused envelope")])
def test_failed_alert_returns_the_error_text(monkeypatch, error):
    """camwatch-v1 notify.v1: a failed alert never raises and is never reported as sent."""
    def refuse(envelope: dict) -> None:
        raise error

    monkeypatch.setattr(notify, "publish", refuse)
    assert notify.alert("Noise heard", "Loud in the garage.", "noise-1") == str(error)
