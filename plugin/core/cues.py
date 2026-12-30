"""Turns a line's performance cue into ElevenLabs audio tags. Pure: no network, no host."""

from __future__ import annotations

import unicodedata
from typing import Any, Optional

# Only these models read square-bracket tags; every other one would speak them.
CUE_MODELS = ("eleven_v4", "eleven_v4_turbo", "eleven_v3")

_TAGS = {
    "volume": {"whisper": "whispers", "soft": "softly", "loud": "loudly", "shout": "shouting"},
    "emotion": {e: e for e in ("happy", "sad", "angry", "surprised", "calm", "tender", "tense")} | {"afraid": "scared"},
    "pace": {"slow": "slowly", "fast": "quickly"},
}
_LONG_PAUSE_MS = 700
_MAX_NOTE = 60


def _clean(value: Any) -> str:
    """Free text that cannot close its tag early or open another."""
    # Marks are part of the letters in Hindi and in decomposed accents, so they stay.
    text = unicodedata.normalize("NFC", str(value or ""))
    kept = "".join(c if c.isalpha() or unicodedata.category(c).startswith("M") or c in " ,'-" else " " for c in text)
    return " ".join(kept.split())[:_MAX_NOTE].strip(" ,'-")


def _tag(kind: str, value: Any) -> str:
    raw = str(value or "").strip()
    known = _TAGS[kind].get(raw.lower())
    if known:
        return f"[{known}]"
    # A typed number such as 0.9x or +10% has no spoken meaning as a tag.
    if any(c.isdigit() for c in raw):
        return ""
    cleaned = _clean(raw)
    return f"[{cleaned}]" if cleaned else ""


def _pace_tag(value: Any) -> str:
    """A typed speed such as 0.9x, 90% or +10% reads as slowly or quickly.

    A bare number from 10 up is a percent, below that a multiplier.
    """
    raw = str(value or "").strip()
    number = raw.rstrip("xX%").strip()
    try:
        speed = float(number)
    except ValueError:
        return _tag("pace", raw)
    if raw.endswith("%") or (not raw.lower().endswith("x") and abs(speed) >= 10):
        speed = 1 + speed / 100 if number[:1] in "+-" else speed / 100
    if speed == 1:
        return ""
    return "[slowly]" if speed < 1 else "[quickly]"


def _pause(ms: Any) -> str:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return ""
    return "[short pause]" if ms < _LONG_PAUSE_MS else "[long pause]"


def cue_tags(performance: Optional[dict[str, Any]], model: str) -> tuple[str, str, str]:
    """(pause before, delivery tags, pause after), all empty for a model that cannot act them."""
    if model not in CUE_MODELS or not isinstance(performance, dict):
        return "", "", ""
    delivery = performance.get("delivery") or {}
    emotion = performance.get("emotion") or {}
    note = _clean(performance.get("acting_note"))
    tags = [
        _tag("volume", delivery.get("volume")),
        _tag("emotion", emotion.get("primary")),
        _pace_tag(delivery.get("pace")),
        f"[{note}]" if note else "",
    ]
    return _pause(delivery.get("pause_before_ms")), " ".join(t for t in tags if t), _pause(delivery.get("pause_after_ms"))


def cue_text(text: str, performance: Optional[dict[str, Any]], model: str) -> str:
    before, tags, after = cue_tags(performance, model)
    return " ".join(p for p in (before, tags, text, after) if p)
