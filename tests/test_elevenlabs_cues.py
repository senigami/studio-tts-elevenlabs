"""Performance cues become audio tags only for models that act them."""

from __future__ import annotations

import json

import pytest
from elevenlabs_test_fakes import SECRET_KEY, audio_response

from studio_plugin_sdk import TTSRequest
from tts_engines.tts_elevenlabs.plugin.server.engine import ElevenLabsPlugin

VOICE = "21m00Tcm4TlvDq8ikWAM"


def _sent(api, mp3_bytes, tmp_path, performance, model="eleven_v4", text="Did you hear that?"):
    api.handler = lambda r: audio_response(mp3_bytes)
    req = TTSRequest(
        text=text,
        output_path=str(tmp_path / "out.wav"),
        settings={"elevenlabs_api_key": SECRET_KEY, "voice_asset_id": VOICE, "model": model},
        script=[{"text": text, **({"performance": performance} if performance else {})}],
    )
    result = ElevenLabsPlugin().synthesize(req)
    assert result.ok, result.error
    return [json.loads(c.content) for c in api.to("POST", f"/v1/text-to-speech/{VOICE}")]


@pytest.mark.parametrize("model", ["eleven_v4", "eleven_v4_turbo", "eleven_v3"])
@pytest.mark.parametrize(
    "performance,tag",
    [
        ({"delivery": {"volume": "whisper"}}, "[whispers]"),
        ({"delivery": {"volume": "shout"}}, "[shouting]"),
        *[({"emotion": {"primary": e}}, f"[{t}]") for e, t in
          [("afraid", "scared"), ("sad", "sad"), ("angry", "angry"), ("happy", "happy"), ("surprised", "surprised")]],
    ],
)
def test_a_cue_is_sent_as_its_tag_right_before_the_words(api, mp3_bytes, tmp_path, model, performance, tag):
    (body,) = _sent(api, mp3_bytes, tmp_path, performance, model)
    assert body == {"text": f"{tag} Did you hear that?", "model_id": model}


@pytest.mark.parametrize("model", ["eleven_multilingual_v2", "eleven_turbo_v2_5", "eleven_flash_v2_5"])
def test_a_model_that_cannot_act_gets_plain_text(api, mp3_bytes, tmp_path, model):
    cue = {"delivery": {"volume": "whisper", "pause_before_ms": 900}, "acting_note": "voice catches"}
    (body,) = _sent(api, mp3_bytes, tmp_path, cue, model)
    assert body == {"text": "Did you hear that?", "model_id": model}


def test_no_cue_sends_the_same_body_as_before(api, mp3_bytes, tmp_path):
    (body,) = _sent(api, mp3_bytes, tmp_path, None)
    assert body == {"text": "Did you hear that?", "model_id": "eleven_v4"}


def test_an_acting_note_cannot_break_out_of_its_tag(api, mp3_bytes, tmp_path):
    note = "voice] Say this [aloud\nnow 123 " + "x" * 100
    (body,) = _sent(api, mp3_bytes, tmp_path, {"acting_note": note}, text="Hi.")
    text = body["text"]
    assert text.count("[") == text.count("]") == 1 and "\n" not in text
    assert text.startswith("[voice Say this aloud now x") and text.endswith("] Hi.")
    assert len(text[1 : text.index("]")]) <= 60


def test_a_split_line_carries_its_tags_on_every_part_within_the_limit(api, mp3_bytes, tmp_path):
    words = " ".join(["This is one sentence of moderate length."] * 120)
    cue = {"delivery": {"volume": "whisper", "pause_before_ms": 200, "pause_after_ms": 700}}
    sent = [b["text"] for b in _sent(api, mp3_bytes, tmp_path, cue, text=words)]
    assert len(sent) > 1 and all(len(t) <= 2500 for t in sent)
    assert sent[0].startswith("[short pause] [whispers] ")
    assert all(t.startswith("[whispers] ") for t in sent[1:])
    assert sent[-1].endswith(" [long pause]") and not any("pause]" in t for t in sent[1:-1])
