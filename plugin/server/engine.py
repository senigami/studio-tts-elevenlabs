"""ElevenLabs plugin engine for Studio 2.0.

Implements the ``StudioTTSEngine`` SDK contract. This module runs inside the
TTS Server subprocess and imports only the SDK, the standard library and the
plugin's own core.
"""

from __future__ import annotations

import json
import os
import tempfile
import wave
from pathlib import Path
from typing import Any

from studio_plugin_sdk import StudioTTSEngine, TTSRequest, TTSResult, VerificationResult
from studio_plugin_sdk.plugin_utils import get_plugin_ctx

from ..core import implementation as core

_PLUGIN_ROOT = Path(__file__).parents[2]
# LAME VBR quality for MP3 output (ffmpeg -q:a), the same value the Studio host defaults to.
_MP3_QUALITY = 2


def _wav_seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, OSError, EOFError):
        return None


def _models_file() -> Path | None:
    try:
        return Path(get_plugin_ctx("elevenlabs").get_plugin_data_dir()) / "models.json"
    except Exception:
        # No host to ask (a bare clone): the list then lasts only as long as the process.
        return None


def _save_models() -> None:
    """Model ids and request limits only: nothing about the key is written."""
    path = _models_file()
    if path is None:
        return
    try:
        path.write_text(json.dumps(core.learned_models()), encoding="utf-8")
    except OSError:
        pass


def _restore_models() -> None:
    path = _models_file()
    if path is None or core.known_model_ids():
        return
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    core.restore_models(saved)


def _drop_models() -> None:
    core.forget_models()
    path = _models_file()
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _saved_key() -> str | None:
    """The key in the settings the host has saved, or None when that cannot be told."""
    models = _models_file()
    if models is None:
        return None
    try:
        saved = json.loads(models.with_name("settings.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = {}
    except (OSError, ValueError):
        return None
    return core.resolve_api_key(saved) or ""


def _line_performance(req: TTSRequest) -> dict[str, Any] | None:
    # A cue directs one line, so a script of several lines has no single cue to apply.
    if not req.script or len(req.script) != 1:
        return None
    return req.script[0].get("performance")


class ElevenLabsPlugin(StudioTTSEngine):
    """ElevenLabs cloud speech synthesis plugin for Audiobook Studio."""

    def info(self) -> dict[str, Any]:
        return {
            "model": core.DEFAULT_MODEL,
            "available_models": core.known_model_ids(),
            "source": "ElevenLabs Cloud API",
        }

    def check_env(self, settings: dict[str, Any] | None = None) -> tuple[bool, str]:
        self._forget_models_of_another_key()
        if not core.resolve_api_key(settings):
            return False, "ElevenLabs needs an API key in engine settings."
        return True, "OK"

    def _forget_models_of_another_key(self) -> None:
        # Judged on the saved key: the host also asks about keys it then refuses to save.
        key = _saved_key()
        if key is None:
            return
        if hasattr(self, "_seen_key") and self._seen_key != key:
            _drop_models()
        self._seen_key = key

    def check_request(self, req: TTSRequest) -> tuple[bool, str]:
        if not req.text or not req.text.strip():
            return False, "text must not be empty."
        if not req.output_path or not req.output_path.strip():
            return False, "output_path must not be empty."
        if Path(req.output_path).suffix.lower() not in (".wav", ".mp3"):
            return False, "output_path must end with .wav or .mp3."
        try:
            core.validate_voice_id(req.settings.get("voice_asset_id"))
            core.resolve_model(req.settings)
        except core.ElevenLabsError as exc:
            return False, str(exc)
        return True, "OK"

    def settings_schema(self) -> dict[str, Any]:
        """The schema file, with the model list the key was last verified against.

        Never calls the network: the list comes from what ``verify`` learned.
        """
        try:
            schema = json.loads((_PLUGIN_ROOT / "settings_schema.json").read_text(encoding="utf-8"))
        except Exception:
            return {"type": "object", "properties": {}}
        self._forget_models_of_another_key()
        _restore_models()
        models = core.known_model_ids()
        model_prop = schema.get("properties", {}).get("model")
        if models and model_prop is not None:
            model_prop["enum"] = models
            if model_prop.get("default") not in models:
                model_prop["default"] = models[0]
        return schema

    def synthesize(self, req: TTSRequest) -> TTSResult:
        ok, msg = self.check_request(req)
        if not ok:
            # A missing voice is the one failure a person fixes themselves, so keep its wording.
            return TTSResult(ok=False, error=msg)

        output_path = Path(req.output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        wants_mp3 = output_path.suffix.lower() == ".mp3"
        temp_wav: Path | None = None
        render_path = output_path
        if wants_mp3:
            fd, tmp = tempfile.mkstemp(prefix=f"{output_path.stem}_", suffix=".wav", dir=output_path.parent)
            os.close(fd)
            temp_wav = render_path = Path(tmp)

        _restore_models()
        try:
            rc = core.elevenlabs_generate(
                req.text.strip(),
                render_path,
                voice_id=req.settings.get("voice_asset_id"),
                settings=req.settings,
                cancel_check=req.cancel_check,
                performance=_line_performance(req),
            )
            if rc != 0:
                return TTSResult(ok=False, error="cancelled")
            if wants_mp3 and self._wav_to_mp3(render_path, output_path) != 0:
                return TTSResult(ok=False, error="ElevenLabs audio could not be converted to MP3.")
        except core.ElevenLabsError as exc:
            return TTSResult(ok=False, error=str(exc), exception=exc)
        finally:
            if temp_wav is not None:
                temp_wav.unlink(missing_ok=True)

        return TTSResult(ok=True, output_path=str(output_path), duration_sec=_wav_seconds(render_path) if not wants_mp3 else None)

    def verify(self, req: TTSRequest) -> VerificationResult:
        """Check the key against the account and report the characters left."""
        self._forget_models_of_another_key()
        api_key = core.resolve_api_key(req.settings)
        if not api_key:
            return VerificationResult(ok=False, message="ElevenLabs needs an API key in engine settings.")
        try:
            subscription = core.get_subscription(api_key)
        except core.ElevenLabsError as exc:
            return VerificationResult(ok=False, message=str(exc))
        try:
            core.fetch_models(api_key)
            _save_models()
        except core.ElevenLabsError:
            # The model list only sharpens the settings picker and the request size limit.
            pass

        used = int(subscription.get("character_count") or 0)
        limit = int(subscription.get("character_limit") or 0)
        remaining = max(limit - used, 0)
        tier = str(subscription.get("tier") or "unknown")
        return VerificationResult(
            ok=True,
            message=f"Connected to ElevenLabs ({tier} plan). {remaining:,} of {limit:,} characters left this period.",
            details={"tier": tier, "characters_remaining": remaining, "character_limit": limit},
        )

    def run_test(self, settings: dict[str, Any] | None = None) -> VerificationResult:
        """Speak one short line with the account's first premade voice; no sample file involved."""
        settings = settings or {}
        self._forget_models_of_another_key()
        ok, msg = self.check_env(settings=settings)
        if not ok:
            return VerificationResult(ok=False, message=msg)

        try:
            voices = core.list_voices(core.resolve_api_key(settings) or "")
        except core.ElevenLabsError as exc:
            return VerificationResult(ok=False, message=str(exc))
        voice = core.pick_test_voice(voices)
        if voice is None:
            return VerificationResult(ok=False, message="This ElevenLabs account has no voices to test with. Add a voice on the ElevenLabs site.")

        # The Engines page plays back assets/test_output.wav after a test.
        assets_dir = _PLUGIN_ROOT / "assets"
        assets_dir.mkdir(exist_ok=True)
        output_path = assets_dir / "test_output.wav"
        test_text = "This is an internal verification test."
        try:
            test_text = json.loads((_PLUGIN_ROOT / "manifest.json").read_text(encoding="utf-8")).get("test_text") or test_text
        except Exception:
            pass

        result = self.synthesize(
            TTSRequest(text=test_text, output_path=str(output_path), settings={**settings, "voice_asset_id": voice["id"]})
        )
        if not result.ok:
            return VerificationResult(ok=False, message=f"Test failed: {result.error}")
        try:
            # Studio's Verify ends up here, so this is where the key's models are learned.
            core.fetch_models(core.resolve_api_key(settings) or "")
            _save_models()
        except core.ElevenLabsError:
            # An unreadable list leaves the built-in one, so no model is hidden by a passing fault.
            pass
        return VerificationResult(ok=True, message=f"Test passed with the voice '{voice['name']}'. Output: {output_path.name}")

    def list_voices(self, settings: dict[str, Any]) -> list[dict[str, Any]]:
        """The account's voices for Voice Lab's picker (the ``stock_voices`` feature)."""
        api_key = core.resolve_api_key(settings)
        if not api_key:
            raise core.ElevenLabsError("ElevenLabs needs an API key in engine settings.")
        return core.list_voices(api_key)

    def shutdown(self) -> None:
        """No persistent resources to clean up."""

    @staticmethod
    def _wav_to_mp3(in_wav: Path, out_mp3: Path) -> int:
        from studio_plugin_sdk.audio import wav_to_mp3 as convert  # noqa: PLC0415

        return convert(in_wav=in_wav, out_mp3=out_mp3, quality=_MP3_QUALITY)
