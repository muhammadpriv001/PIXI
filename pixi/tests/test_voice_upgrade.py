"""Tests for the PIXI voice-input upgrade (audio validation/VAD + transcription)."""
from __future__ import annotations

import io
import sys
import types
import unittest
import wave
from unittest import mock

import numpy as np


def _tone(duration: float = 0.5, freq: float = 220.0, amp: float = 0.2,
          sr: int = 16000) -> np.ndarray:
    t = np.arange(int(duration * sr), dtype=np.float64) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float64)


def _wav(audio: np.ndarray, sr: int = 16000) -> bytes:
    from app import audio as audio_mod
    return audio_mod.encode_wav(audio, sr)


def _stereo_wav_8k(duration: float = 0.6) -> bytes:
    sr = 8000
    t = np.arange(int(duration * sr), dtype=np.float64) / sr
    mono = 0.2 * np.sin(2 * np.pi * 220.0 * t)
    stereo = np.stack([mono, mono], axis=1)
    pcm = np.clip(stereo * 32767.0, -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class AudioModuleTests(unittest.TestCase):
    def setUp(self):
        from app import audio as audio_mod
        audio_mod.reset_silero_cache()

    def test_valid_wav_processed_to_16k_mono(self):
        from app import audio as audio_mod
        raw = _wav(_tone(0.8))
        res = audio_mod.process_audio(raw)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["error"], "")
        self.assertEqual(res["format"], "wav")
        self.assertEqual(res["sample_rate"], 16000)
        self.assertEqual(res["channels"], 1)
        self.assertAlmostEqual(res["duration"], 0.8, places=2)
        self.assertTrue(res["vad"]["has_speech"])
        self.assertIn("normalized_wav", res)
        self.assertIn("wav", res)

    def test_stereo_8k_converted_to_16k_mono(self):
        from app import audio as audio_mod
        raw = _stereo_wav_8k(0.6)
        res = audio_mod.process_audio(raw)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["sample_rate"], 16000)
        self.assertEqual(res["channels"], 1)
        self.assertAlmostEqual(res["duration"], 0.6, places=1)
        # Decoded normalized clip is valid 16k mono WAV.
        decoded, sr = audio_mod.validate_audio_bytes(res["normalized_wav"])[:2]
        self.assertEqual(sr, 16000)
        self.assertEqual(decoded.ndim, 1)

    def test_empty_corrupted_and_unsupported_audio(self):
        from app import audio as audio_mod
        self.assertEqual(audio_mod.process_audio(b"")["error"], audio_mod.ERR_EMPTY)
        corrupted = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00" + b"\x00" * 30
        self.assertEqual(audio_mod.process_audio(corrupted)["error"], audio_mod.ERR_CORRUPTED)
        garbage = b"not audio at all" * 20
        self.assertEqual(audio_mod.process_audio(garbage)["error"], audio_mod.ERR_UNSUPPORTED)

    def test_silence_and_long_silence_rejected(self):
        from app import audio as audio_mod
        raw = _wav(np.zeros(16000 * 3, dtype=np.float64))
        res = audio_mod.process_audio(raw)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], audio_mod.ERR_SILENT)
        info = audio_mod.detect_silence(np.zeros(16000, dtype=np.float64), 16000)
        self.assertTrue(info["is_silent"])

    def test_background_noise_only_is_silent_but_speech_over_noise_passes(self):
        from app import audio as audio_mod
        rng = np.random.default_rng(0)
        noise = rng.normal(0.0, 0.003, 16000)
        self.assertFalse(audio_mod.detect_speech(noise, 16000)["has_speech"])
        speech = _tone(1.0, amp=0.2) + rng.normal(0.0, 0.003, 16000)
        self.assertTrue(audio_mod.detect_speech(speech, 16000)["has_speech"])

    def test_leading_and_trailing_silence_trimmed(self):
        from app import audio as audio_mod
        clip = np.concatenate([
            np.zeros(16000, dtype=np.float64),
            _tone(0.5, amp=0.2),
            np.zeros(16000, dtype=np.float64),
        ])
        res = audio_mod.process_audio(_wav(clip))
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["trimmed"])
        self.assertLess(res["trimmed_duration"], 1.1)
        self.assertGreater(res["trimmed_duration"], 0.4)
        self.assertLess(res["trimmed_duration"], res["duration"])

    def test_min_and_max_duration_configurable(self):
        from app import audio as audio_mod
        raw = _wav(_tone(0.5))
        short = audio_mod.process_audio(raw, min_duration=1.0)
        self.assertFalse(short["ok"])
        self.assertEqual(short["error"], audio_mod.ERR_TOO_SHORT)
        long = audio_mod.process_audio(raw, max_duration=0.25)
        self.assertFalse(long["ok"])
        self.assertEqual(long["error"], audio_mod.ERR_TOO_LONG)

    def test_silero_falls_back_to_energy_vad_without_local_model(self):
        from app import audio as audio_mod
        with mock.patch.object(audio_mod.config, "VAD_MODEL_PATH", "Z:/does/not/exist.jit"):
            audio_mod.reset_silero_cache()
            res = audio_mod.detect_speech(_tone(0.5), 16000)
            self.assertEqual(res["backend"], "energy")
            self.assertTrue(res["has_speech"])
            self.assertIsNone(audio_mod._SILERO["model"])
            # Loader result is cached (checked flag set) and reused.
            self.assertTrue(audio_mod._SILERO["checked"])


class SttTests(unittest.TestCase):
    def _fake_sr(self, behavior):
        mod = types.ModuleType("speech_recognition")

        class UnknownValueError(Exception):
            pass

        class RequestError(Exception):
            pass

        class AudioData:
            def __init__(self, *args, **kwargs):
                pass

        class Recognizer:
            def __init__(self):
                self.operation_timeout = None

            def recognize_google(self, audio_data, language="en-US"):
                return behavior(language)

        mod.UnknownValueError = UnknownValueError
        mod.RequestError = RequestError
        mod.AudioData = AudioData
        mod.Recognizer = Recognizer
        return mod

    def test_vocabulary_normalisation_is_conservative(self):
        from app import stt
        self.assertEqual(
            stt.normalize_with_vocabulary("Pixie open code whats app", ["PIXI"]),
            "PIXI OpenCode WhatsApp",
        )
        plain = "Delete the old project folder."
        self.assertEqual(stt.normalize_with_vocabulary(plain, ["PIXI"]), plain)
        self.assertEqual(
            stt.normalize_with_vocabulary("open my proj please", ["MyProj=my proj"]),
            "open MyProj please",
        )

    def test_detailed_metadata_success_and_no_invented_confidence(self):
        from app import stt
        raw = _wav(_tone(0.6, amp=0.2))
        fake = self._fake_sr(lambda locale: "Pixie delete the old folder")
        with mock.patch.dict(sys.modules, {"speech_recognition": fake}):
            res = stt.transcribe_google_detailed(raw, "auto")
        self.assertEqual(res["text"], "PIXI delete the old folder")
        self.assertEqual(res["requested_language"], "auto")
        self.assertEqual(res["detected_language"], "en")
        self.assertEqual(res["locale"], "en-US")
        self.assertEqual(res["provider"], "google_web_speech")
        self.assertTrue(res["model"])
        self.assertIsNone(res["confidence"])
        self.assertEqual(res["error"], "")
        self.assertGreaterEqual(res["processing_ms"], 0.0)

    def test_detailed_requested_urdu_and_error_metadata(self):
        from app import stt
        raw = _wav(_tone(0.6, amp=0.2))
        seen = []

        def ok(locale):
            seen.append(locale)
            return "salam"

        with mock.patch.dict(sys.modules, {"speech_recognition": self._fake_sr(ok)}):
            res = stt.transcribe_google_detailed(raw, "ur")
        self.assertEqual(seen, ["ur-PK"])
        self.assertEqual(res["detected_language"], "ur")
        self.assertEqual(res["text"], "salam")

        fake = self._fake_sr(lambda locale: (_ for _ in ()).throw(fake.UnknownValueError()))
        with mock.patch.dict(sys.modules, {"speech_recognition": fake}):
            err = stt.transcribe_google_detailed(raw, "auto")
        self.assertEqual(err["text"], "")
        self.assertEqual(err["error"], "unintelligible")
        self.assertIsNone(err["confidence"])

    def test_legacy_tuple_contract_preserved(self):
        from app import stt
        raw = _wav(_tone(0.6, amp=0.2))
        with mock.patch.dict(sys.modules, {"speech_recognition": self._fake_sr(lambda locale: "hello")}):
            text, err = stt.transcribe_google(raw, "en")
        self.assertEqual((text, err), ("hello", ""))


class VoicePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import main as main_mod
        cls.main = main_mod

    def test_confidence_parsing(self):
        p = self.main._parse_confidence
        self.assertEqual(p("0.85"), 0.85)
        self.assertIsNone(p(""))
        self.assertIsNone(p("abc"))
        self.assertIsNone(p("1.5"))

    def test_dangerous_command_detection_and_multilingual(self):
        d = self.main._detect_dangerous_command
        self.assertTrue(d("Delete the old project folder."))
        self.assertTrue(d("folder delete karo"))
        self.assertTrue(d("Remove-Item C:/tmp/x"))
        self.assertEqual(d("Hello PIXI, how are you?"), "")

    def test_guard_only_requires_confirmation_for_uncertain_dangerous(self):
        guard = self.main._voice_command_guard
        ordinary = {"confidence": None}
        self.assertFalse(guard("Hello PIXI, how are you?", ordinary)["required"])
        # No provider confidence -> dangerous command must not silently execute.
        g = guard("Delete the old project folder.", ordinary)
        self.assertTrue(g["required"])
        self.assertIn("confidence_unavailable", g["reasons"])
        # High browser confidence -> clear command does not need confirmation.
        high = {"confidence": 0.95}
        self.assertFalse(guard("Delete the old project folder.", high)["required"])
        # Low confidence -> confirm.
        low = {"confidence": 0.2}
        g2 = guard("Delete the old project folder.", low)
        self.assertTrue(g2["required"])
        self.assertIn("low_confidence", g2["reasons"])

    def test_chat_voice_validation_order_and_response_metadata(self):
        from fastapi.testclient import TestClient
        from app import audio as audio_mod
        m = self.main
        client = TestClient(m.app)
        raw = _wav(_tone(0.8, amp=0.2))
        verify_calls = []

        def fake_verify(wav):
            verify_calls.append(wav)
            return {"ok": True, "speaker": "owner", "score": 5.0, "scores": []}

        fake_meta = {
            "text": "PIXI delete the old project folder",
            "requested_language": "auto",
            "detected_language": "en",
            "language": "en",
            "locale": "en-US",
            "provider": "google_web_speech",
            "model": "google-web-speech",
            "processing_ms": 12.3,
            "confidence": None,
            "error": "",
        }
        with mock.patch.object(m.voice, "verify", side_effect=fake_verify), \
             mock.patch.object(m, "_transcription_vocabulary", return_value=["PIXI"]), \
             mock.patch.object(m.stt, "transcribe_google_detailed", return_value=dict(fake_meta)):
            resp = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", raw, "audio/wav")},
                data={"lang": "auto"},
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["text"], fake_meta["text"])
        self.assertEqual(data["transcription"]["provider"], "google_web_speech")
        self.assertIsNone(data["transcription"]["confidence"])
        self.assertTrue(data["needs_confirmation"])
        self.assertIn("confirm_prompt", data)
        self.assertEqual(len(verify_calls), 1)
        # Verify received normalized 16k WAV, not the raw unvalidated bytes.
        self.assertIsInstance(verify_calls[0], bytes)
        self.assertNotEqual(verify_calls[0], raw)
        self.assertEqual(data["audio"]["format"], "wav")

    def test_chat_voice_unrecognised_speaker_never_transcribes(self):
        from fastapi.testclient import TestClient
        m = self.main
        client = TestClient(m.app)
        raw = _wav(_tone(0.8, amp=0.2))
        transcribe = mock.Mock(return_value={"text": "hello", "error": ""})
        with mock.patch.object(m.voice, "verify", return_value={"ok": False, "scores": []}), \
             mock.patch.object(m, "_transcription_vocabulary", return_value=["PIXI"]), \
             mock.patch.object(m.stt, "transcribe_google_detailed", transcribe):
            resp = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", raw, "audio/wav")},
                data={"lang": "auto"},
            )
        data = resp.json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["reason"], "not_recognised")
        transcribe.assert_not_called()

    def test_chat_voice_rejects_silent_short_corrupt_before_verify(self):
        from fastapi.testclient import TestClient
        from app import audio as audio_mod
        m = self.main
        client = TestClient(m.app)
        verify = mock.Mock(return_value={"ok": True})
        with mock.patch.object(m.voice, "verify", verify):
            silent = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", _wav(np.zeros(16000 * 2)), "audio/wav")},
                data={"lang": "auto"},
            ).json()
            short = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", _wav(_tone(0.1)), "audio/wav")},
                data={"lang": "auto"},
            ).json()
            corrupt = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", b"RIFF\x00\x00\x00\x00WAVEjunk", "audio/wav")},
                data={"lang": "auto"},
            ).json()
        self.assertEqual(silent["reason"], audio_mod.ERR_SILENT)
        self.assertEqual(short["reason"], audio_mod.ERR_TOO_SHORT)
        self.assertEqual(corrupt["reason"], audio_mod.ERR_CORRUPTED)
        verify.assert_not_called()

    def test_chat_voice_browser_confidence_allows_clear_dangerous_command(self):
        from fastapi.testclient import TestClient
        m = self.main
        client = TestClient(m.app)
        raw = _wav(_tone(0.8, amp=0.2))
        with mock.patch.object(m.voice, "verify", return_value={"ok": True, "speaker": "owner", "score": 5.0, "scores": []}), \
             mock.patch.object(m, "_transcription_vocabulary", return_value=["PIXI"]):
            resp = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", raw, "audio/wav")},
                data={
                    "lang": "en",
                    "browser_text": "Delete the old project folder.",
                    "browser_confidence": "0.95",
                },
            ).json()
        self.assertTrue(resp["ok"], resp)
        self.assertEqual(resp["transcription"]["provider"], "browser_web_speech")
        self.assertEqual(resp["transcription"]["confidence"], 0.95)
        self.assertFalse(resp["needs_confirmation"])

    def test_chat_voice_ordinary_conversation_no_confirmation(self):
        from fastapi.testclient import TestClient
        m = self.main
        client = TestClient(m.app)
        raw = _wav(_tone(0.8, amp=0.2))
        with mock.patch.object(m.voice, "verify", return_value={"ok": True, "speaker": "owner", "score": 5.0, "scores": []}), \
             mock.patch.object(m, "_transcription_vocabulary", return_value=["PIXI"]):
            resp = client.post(
                "/api/chat/voice",
                files={"audio": ("voice.wav", raw, "audio/wav")},
                data={"lang": "en", "browser_text": "Hello PIXI, how are you?", "browser_confidence": "0.9"},
            ).json()
        self.assertTrue(resp["ok"], resp)
        self.assertFalse(resp["needs_confirmation"])

    def test_voice_verify_validates_before_verify(self):
        from fastapi.testclient import TestClient
        m = self.main
        client = TestClient(m.app)
        verify = mock.Mock(return_value={"ok": True, "speaker": "owner", "score": 5.0, "scores": []})
        with mock.patch.object(m.voice, "verify", verify):
            corrupt = client.post(
                "/api/voice/verify",
                files={"audio": ("voice.wav", b"not-a-wav", "audio/wav")},
            ).json()
        self.assertFalse(corrupt["ok"])
        self.assertIn("reason", corrupt)
        verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
