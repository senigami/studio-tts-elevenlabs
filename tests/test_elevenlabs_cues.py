"""Performance cues become audio tags only for models that act them."""

from __future__ import annotations

import json
import unicodedata

import httpx
import pytest
from elevenlabs_test_fakes import SECRET_KEY, audio_response, plugin_dir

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


@pytest.mark.parametrize("pace,tag", [("0.9x", "[slowly] "), ("90%", "[slowly] "), ("-10%", "[slowly] "), ("1.2", "[quickly] "), ("+10%", "[quickly] "), ("1x", "")])
def test_a_typed_pace_number_is_sent_as_slowly_or_quickly(api, mp3_bytes, tmp_path, pace, tag):
    (body,) = _sent(api, mp3_bytes, tmp_path, {"delivery": {"pace": pace}}, text="Hi.")
    assert body["text"] == f"{tag}Hi."


def _verified_models(api, mp3_bytes, monkeypatch, tmp_path, models_response):
    from tts_engines.tts_elevenlabs.plugin.server import engine as server_engine

    monkeypatch.setattr(server_engine, "_PLUGIN_ROOT", tmp_path)
    (tmp_path / "settings_schema.json").write_text((plugin_dir() / "settings_schema.json").read_text())

    def handler(request):
        if request.url.path == "/v2/voices":
            return httpx.Response(200, json={"voices": [{"voice_id": VOICE, "name": "A", "category": "premade"}]})
        if request.url.path == "/v1/models":
            return models_response
        return audio_response(mp3_bytes)

    api.handler = handler
    plugin = ElevenLabsPlugin()
    result = plugin.run_test(settings={"elevenlabs_api_key": SECRET_KEY})
    assert result.ok, result.message
    return plugin.settings_schema()["properties"]["model"]["enum"]


def test_a_passed_test_learns_that_the_key_has_no_v4(api, mp3_bytes, monkeypatch, tmp_path):
    listed = httpx.Response(200, json=[{"model_id": "eleven_multilingual_v2", "can_do_text_to_speech": True}])
    assert _verified_models(api, mp3_bytes, monkeypatch, tmp_path, listed) == ["eleven_multilingual_v2"]


def test_an_unreadable_model_list_keeps_v4_offered(api, mp3_bytes, monkeypatch, tmp_path):
    assert "eleven_v4" in _verified_models(api, mp3_bytes, monkeypatch, tmp_path, httpx.Response(500, json={}))


def _save_key(data_dir, key):
    """What the host writes when a settings save goes through."""
    (data_dir / "settings.json").write_text(json.dumps({"elevenlabs_api_key": key}))


def _restart():
    from tts_engines.tts_elevenlabs.plugin.core import implementation as impl

    impl.forget_models()
    return ElevenLabsPlugin()


def _offered(plugin):
    return plugin.settings_schema()["properties"]["model"]["enum"]


def test_the_learned_model_list_survives_a_restart_until_the_key_changes(api, mp3_bytes, monkeypatch, tmp_path, _private_data_dir):
    listed = httpx.Response(200, json=[{"model_id": "eleven_multilingual_v2", "can_do_text_to_speech": True}])
    _verified_models(api, mp3_bytes, monkeypatch, tmp_path, listed)

    assert not any(SECRET_KEY in f.read_text() for f in _private_data_dir.iterdir())
    _save_key(_private_data_dir, SECRET_KEY)
    plugin = _restart()
    plugin.check_env(settings={"elevenlabs_api_key": SECRET_KEY})
    assert _offered(plugin) == ["eleven_multilingual_v2"]

    # The host asks about a new key before saving it, and may then refuse the save.
    plugin.check_env(settings={"elevenlabs_api_key": "sk_another"})
    assert _offered(plugin) == ["eleven_multilingual_v2"]

    _save_key(_private_data_dir, "sk_another")
    assert "eleven_v4" in _offered(plugin)
    assert "eleven_v4" in _offered(_restart())


@pytest.mark.parametrize("note", ["धीरे से बोलो", "cafe\u0301 voice"])
def test_a_note_keeps_its_combining_marks(api, mp3_bytes, tmp_path, note):
    (body,) = _sent(api, mp3_bytes, tmp_path, {"acting_note": note}, "eleven_v4")
    assert body["text"] == f"[{unicodedata.normalize('NFC', note)}] Did you hear that?"


@pytest.mark.parametrize("pace, tag", [("90", "[slowly]"), ("110", "[quickly]"), ("+10", "[quickly]"), ("1.5", "[quickly]"), ("0.9", "[slowly]")])
def test_a_bare_pace_number_is_a_percent_from_ten_up(api, mp3_bytes, tmp_path, pace, tag):
    (body,) = _sent(api, mp3_bytes, tmp_path, {"delivery": {"pace": pace}}, "eleven_v4")
    assert body["text"] == f"{tag} Did you hear that?"


def test_the_manifest_says_intensity_is_not_acted():
    manifest = json.loads((plugin_dir() / "manifest.json").read_text())
    assert "intensity" in manifest["behavior"]["cue_unsupported"]
