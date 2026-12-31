"""Phone alerts for every watch in this folder, through TeleFi (a notification service)."""
from __future__ import annotations

from telefi import envelope, publish

SOURCE = "camwatch"


def alert(title: str, insight: str, key: str, loud: bool = True) -> str | None:
    """Send one alert. loud goes to Telegram at once; quiet goes to TeleFi's file only.

    `key` makes a repeat of the same event a no-op. Returns an error text instead of raising,
    because a failed alert must never stop a watch.
    """
    try:
        publish(envelope(source=SOURCE, kind="result", severity="critical" if loud else "info",
                         title=title, insight=insight, dedup_key=f"{SOURCE}-{key}"))
    except (OSError, ValueError) as e:  # boundary: a missing spool folder or a refused envelope
        return str(e)
    return None
