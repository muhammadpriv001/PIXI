"""Tests for the PIXI speech output upgrade (streaming TTS, profiles, mood, cache)."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock


def _fake_edge_tts(*, fail: bool = False):
    mod = types.ModuleType("edge_tts")
    mod.calls = []

    class Communicate:
        def __init__(self, text, voice, rate="+0%", pitch="+0Hz"):
            self.text, self.voice, self.rate, self.pitch = text, voice, rate, pitch
            mod.calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch})

        async def save(self, path):
            if fail:
                raise RuntimeError("edge offline")
            Path(path).write_bytes(b"ID3" + self.text.encode("utf-8"))

    mod.Communicate = Communicate
    return mod


class SpeechTextTests(unittest.TestCase):
    def test_prose_strips_markdown_and_code_but_keeps_numbers(self):
        from app import speech
        raw = (
            "## Result\n"
            "**PIXI** found `42` items costing $3.50.\n"
            "```python\nprint('secret')\n```\n"
            "See [docs](https://example.com) — done!"
        )
        out = speech.prepare(raw)
        self.assertIn("Piksee", out)
        self.assertIn("42", out)
        self.assertIn("3.50", out)
        self.assertNotIn("secret", out)
        self.assertNotIn("**", out)
        self.assertNotIn("https://", out)
        self.assertNotIn("##", out)

    def test_sentence_segmentation_handles_abbreviations_decimals_and_punctuation(self):
        from app import speech
        sents = speech.split_sentences("Dr. Smith paid 3.14 dollars. Really? Yes!")
        self.assertEqual(sents, ["Dr. Smith paid 3.14 dollars.", "Really?", "Yes!"])

    def test_long_text_beats_are_sentence_sized_not_tiny_fragments(self):
        from app import speech
        text = (
            "First sentence is short. Second sentence has a bit more detail, "
            "with a comma, and keeps going for a while so it should wrap naturally. "
            "Third sentence finishes the reply cleanly."
        )
        beats = speech.beats(text, max_chars=90)
        self.assertGreaterEqual(len(beats), 2)
        self.assertTrue(all(len(b) <= 90 for b in beats))
        self.assertTrue(any("First sentence" in b for b in beats))
        self.assertTrue(any("Third sentence" in b for b in beats))
        # Never one word per chunk.
        self.assertTrue(all(len(b.split()) >= 2 for b in beats))


class SpeechProfileTests(unittest.TestCase):
    def test_persona_profiles_have_distinct_voices_and_languages(self):
        from app import speech
        pixi = speech.voice_profile("pixi", lang="en")
        atlas = speech.voice_profile("atlas", lang="en")
        mira = speech.voice_profile("mira", lang="en")
        self.assertEqual(pixi["voice"], "en-GB-SoniaNeural")
        self.assertEqual(atlas["voice"], "en-GB-ThomasNeural")
        self.assertEqual(mira["voice"], "en-US-MichelleNeural")
        self.assertNotEqual(pixi["voice"], atlas["voice"])
        hi = speech.voice_profile("atlas", lang="hi")
        self.assertEqual(hi["voice"], "hi-IN-MadhurNeural")
        # Persona language is honored when lang is auto.
        persona = {"id": "atlas", "voice_id": "atlas", "language": "ur"}
        ur = speech.voice_profile(None, persona=persona, lang="auto")
        self.assertEqual(ur["lang"], "ur")
        self.assertEqual(ur["voice"], "ur-PK-AsadNeural")

    def test_mood_changes_delivery_modestly(self):
        from app import speech
        neutral = speech.voice_profile("pixi", mood="neutral")
        calm = speech.voice_profile("pixi", mood="calm")
        excited = speech.voice_profile("pixi", mood="excited")
        sad = speech.voice_profile("pixi", mood="sad")
        urgent = speech.voice_profile("pixi", mood="urgent")
        curious = speech.voice_profile("pixi", mood="curious")
        self.assertEqual(calm["delivery_style"], "relaxed")
        self.assertEqual(excited["delivery_style"], "energetic")
        self.assertEqual(sad["delivery_style"], "gentle")
        self.assertEqual(urgent["delivery_style"], "direct")
        self.assertEqual(curious["delivery_style"], "expressive")
        self.assertLess(speech._parse_pct(calm["rate"]), speech._parse_pct(excited["rate"]))
        self.assertGreater(speech._parse_pct(excited["rate"]), speech._parse_pct(neutral["rate"]))
        # Modest shifts: never theatrical.
        self.assertLessEqual(abs(speech._parse_pct(excited["rate"]) - speech._parse_pct(neutral["rate"])), 8)
        self.assertLessEqual(abs(speech._parse_hz(sad["pitch"]) - speech._parse_hz(neutral["pitch"])), 4)

    def test_mood_dict_from_mood_module_is_accepted(self):
        from app import speech
        prof = speech.voice_profile("pixi", mood={"label": "calm", "confidence": 0.8})
        self.assertEqual(prof["mood"], "calm")
        self.assertEqual(prof["delivery_style"], "relaxed")

    def test_provider_selection_prefers_existing_options(self):
        from app import config, speech
        with mock.patch.object(config, "TTS_PROVIDER", "auto"), \
             mock.patch.object(speech, "_edge_available", return_value=True), \
             mock.patch.object(speech, "fish_api_key", return_value=""):
            self.assertEqual(speech.select_provider(speech.voice_profile("pixi")), "edge")
            fish_prof = speech.voice_profile("pixi")
            fish_prof["fish_reference_id"] = "ref-1"
            self.assertEqual(speech.select_provider(fish_prof), "edge")
        with mock.patch.object(config, "TTS_PROVIDER", "auto"), \
             mock.patch.object(speech, "_edge_available", return_value=True), \
             mock.patch.object(speech, "fish_api_key", return_value="key"):
            fish_prof = dict(speech.voice_profile("pixi"))
            fish_prof["fish_reference_id"] = "ref-1"
            self.assertEqual(speech.select_provider(fish_prof), "fish")
        sapi = speech.voice_profile("sapi:Microsoft Zira Desktop")
        self.assertEqual(sapi["provider"], "sapi")
        self.assertEqual(speech.select_provider(sapi), "sapi")


class SpeechSynthesisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.patches = [
            mock.patch("app.config.TTS_CACHE", self.cache),
            mock.patch("app.config.TTS_PROVIDER", "auto"),
            mock.patch("app.speech.fish_api_key", return_value=""),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_plan_short_and_long_response(self):
        from app import speech
        fake = _fake_edge_tts()
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            short = speech.plan_speech("Hello PIXI.", voice_id="pixi", lang="en")
            self.assertEqual(len(short["chunks"]), 1)
            self.assertEqual(short["meta"]["provider"], "edge")
            self.assertEqual(short["meta"]["chunk_count"], 1)
            self.assertEqual(short["text"], "Hello Piksee.")
            long_text = " ".join(
                f"Sentence number {i} explains an important detail with numbers like {i * 1.5}."
                for i in range(1, 12)
            )
            long_plan = speech.plan_speech(long_text, voice_id="atlas", lang="en")
            self.assertGreater(long_plan["chunk_count"], 3)
            self.assertEqual([c["index"] for c in long_plan["chunk_meta"]],
                             list(range(long_plan["chunk_count"])))
            joined = " ".join(long_plan["chunks"])
            self.assertIn("Sentence number 1", joined)
            self.assertIn("Sentence number 11", joined)
            for c in long_plan["chunks"]:
                self.assertLessEqual(len(c), app_limit())

    def test_synthesis_caches_audio_by_provider_voice_and_text(self):
        from app import speech
        fake = _fake_edge_tts()
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            first = asyncio.run(speech.synthesize("Hello PIXI.", voice_id="pixi", lang="en"))
            second = asyncio.run(speech.synthesize("Hello PIXI.", voice_id="pixi", lang="en"))
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertEqual(first["path"], second["path"])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["text"], "Hello Piksee.")
        self.assertTrue(first["path"].exists())

    def test_provider_failure_raises_structured_error(self):
        from app import speech
        fake = _fake_edge_tts(fail=True)
        with mock.patch.dict(sys.modules, {"edge_tts": fake}), \
             mock.patch("app.speech.asyncio.sleep", new=mock.AsyncMock()):
            with self.assertRaises(speech.SpeechError) as ctx:
                asyncio.run(speech.synthesize("Hello.", voice_id="pixi", lang="en"))
        self.assertEqual(ctx.exception.code, "provider_failed")
        self.assertEqual(ctx.exception.status, 502)
        self.assertEqual(ctx.exception.provider, "edge")

    def test_fish_failure_falls_back_to_edge(self):
        from app import speech
        fake = _fake_edge_tts()
        prof = speech.voice_profile("pixi", lang="en")
        prof["fish_reference_id"] = "ref-1"
        prof["provider"] = "fish"
        async def boom(*args, **kwargs):
            raise speech.SpeechError("fish down", code="provider_failed", status=502, provider="fish")
        with mock.patch.dict(sys.modules, {"edge_tts": fake}), \
             mock.patch.object(speech, "fish_api_key", return_value="key"), \
             mock.patch.object(speech, "_synth_fish", side_effect=boom):
            res = asyncio.run(speech.synthesize_prepared("Hello there.", prof))
        self.assertEqual(res["provider"], "edge")
        self.assertEqual(res.get("fallback_from"), "fish")
        self.assertTrue(res["path"].exists())

    def test_sapi_voice_uses_local_renderer(self):
        from app import speech
        calls = []

        def fake_render(text, voice_name, out, rate="+0%", pitch="+0Hz", tone="natural"):
            calls.append({"text": text, "voice_name": voice_name, "rate": rate,
                          "pitch": pitch, "tone": tone})
            out.write_bytes(b"RIFF" + b"\x00" * 200)

        with mock.patch.object(speech, "render_sapi_wav", side_effect=fake_render):
            res = asyncio.run(speech.synthesize("Hello.", voice_id="sapi:Test Voice"))
            calm = asyncio.run(speech.synthesize(
                "Hello.", voice_id="sapi:Test Voice", mood="calm"))
        self.assertEqual(res["provider"], "sapi")
        self.assertEqual(res["mime"], "audio/wav")
        self.assertTrue(str(res["path"]).endswith(".wav"))
        self.assertEqual(calls[0]["tone"], "natural")
        self.assertLessEqual(speech._parse_hz(calls[1]["pitch"]), -1)
        self.assertEqual(calls[1]["tone"], "warm")
        self.assertNotEqual(res["path"], calm["path"])

    def test_edge_fish_cache_keys_include_tone_and_pitch(self):
        from app import speech
        base = {"voice": "en-US-AvaNeural", "rate": "+0%", "pitch": "+4Hz", "tone": "warm"}
        self.assertNotEqual(speech.cache_key("hi", base, "edge"),
                            speech.cache_key("hi", {**base, "tone": "soft"}, "edge"))
        self.assertNotEqual(speech.cache_key("hi", base, "edge"),
                            speech.cache_key("hi", {**base, "pitch": "+10Hz"}, "edge"))
        fish = {"fish_reference_id": "ref", "fish_model": "s1", "rate": "+0%",
                "pitch": "+4Hz", "tone": "warm"}
        self.assertNotEqual(speech.cache_key("hi", fish, "fish"),
                            speech.cache_key("hi", {**fish, "tone": "soft"}, "fish"))
        self.assertNotEqual(speech.cache_key("hi", fish, "fish"),
                            speech.cache_key("hi", {**fish, "pitch": "+10Hz"}, "fish"))

    def test_edge_ignores_native_pitch_and_applies_local_dsp(self):
        from app import speech, voice_dsp
        import numpy as np
        import soundfile as sf
        sr = 22050
        t = np.arange(sr) / sr
        fake = types.ModuleType("edge_tts")
        fake.calls = []

        class Communicate:
            def __init__(self, text, voice, rate="+0%", pitch="+0Hz"):
                fake.calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch})

            async def save(self, path):
                sf.write(str(path), 0.4 * np.sin(2 * np.pi * 220 * t), sr,
                         format="MP3", subtype="MPEG_LAYER_III")

        fake.Communicate = Communicate
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            res = asyncio.run(speech.synthesize("Tone test.", voice_id="pixi", lang="en"))
        self.assertEqual(fake.calls[0]["pitch"], "+0Hz")
        self.assertEqual(res["tone"], "warm")
        # pixi default is +4Hz/warm -> peak should move to ~229 Hz.
        data, rate = sf.read(str(res["path"]), always_2d=True)
        mono = data[:, 0] * np.hanning(len(data))
        spec = np.abs(np.fft.rfft(mono))
        freqs = np.fft.rfftfreq(len(mono), 1.0 / rate)
        peak = float(freqs[int(np.argmax(spec))])
        self.assertAlmostEqual(peak, 228.8, delta=8.0)

    def test_fish_synthesis_applies_local_dsp(self):
        from app import speech
        import numpy as np
        import soundfile as sf
        sr = 22050
        t = np.arange(sr) / sr
        prof = speech.voice_profile("nova", lang="en")
        prof["fish_reference_id"] = "ref-1"
        prof["provider"] = "fish"
        # nova default: bright / +10Hz -> ~242 Hz on 220 Hz source.
        async def fake_fish(text, profile, out):
            sf.write(str(out), 0.4 * np.sin(2 * np.pi * 220 * t), sr,
                     format="MP3", subtype="MPEG_LAYER_III")
        with mock.patch.object(speech, "fish_api_key", return_value="key"), \
             mock.patch.object(speech, "_synth_fish", side_effect=fake_fish):
            res = asyncio.run(speech.synthesize_prepared("Fish test.", prof))
        self.assertEqual(res["provider"], "fish")
        data, rate = sf.read(str(res["path"]), always_2d=True)
        mono = data[:, 0] * np.hanning(len(data))
        spec = np.abs(np.fft.rfft(mono))
        freqs = np.fft.rfftfreq(len(mono), 1.0 / rate)
        peak = float(freqs[int(np.argmax(spec))])
        self.assertAlmostEqual(peak, 242.0, delta=9.0)

    def test_stream_speech_emits_ordered_chunks_and_cancels(self):
        from app import speech
        fake = _fake_edge_tts()
        text = "First beat is here. Second beat follows. Third beat ends it."

        async def run_stream(disconnecting=False):
            calls = {"n": 0}
            async def disconnected():
                calls["n"] += 1
                return disconnecting and calls["n"] >= 2
            frames = []
            async for frame in speech.stream_speech(
                text, voice_id="pixi", lang="en", beat_chars=40,
                is_disconnected=disconnected,
            ):
                frames.append(frame)
            return frames

        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            frames = asyncio.run(run_stream(False))
            self.assertEqual(frames[0]["type"], "meta")
            chunk_frames = [f for f in frames if f["type"] == "chunk"]
            self.assertEqual([f["index"] for f in chunk_frames], list(range(len(chunk_frames))))
            self.assertGreaterEqual(len(chunk_frames), 2)
            decoded = [base64.b64decode(f["audio"]).decode("utf-8") for f in chunk_frames]
            self.assertTrue(decoded[0].endswith("First beat is here."))
            self.assertEqual(frames[-1]["type"], "done")
            self.assertTrue(frames[-1]["ok"])
            # Cancellation after the first chunk stops later generation.
            cancelled_frames = asyncio.run(run_stream(True))
            self.assertEqual([f["type"] for f in cancelled_frames], ["meta", "chunk", "cancelled"])

    def test_stream_speech_reports_error_frame_for_browser_fallback(self):
        from app import speech
        fake = _fake_edge_tts(fail=True)
        async def collect():
            out = []
            async for f in speech.stream_speech("Hello.", voice_id="pixi", lang="en"):
                out.append(f)
            return out
        with mock.patch.dict(sys.modules, {"edge_tts": fake}), \
             mock.patch("app.speech.asyncio.sleep", new=mock.AsyncMock()):
            frames = asyncio.run(collect())
        self.assertEqual(frames[0]["type"], "meta")
        errs = [f for f in frames if f["type"] == "chunk_error"]
        self.assertTrue(errs)
        self.assertEqual(errs[0]["fallback"], "browser")
        self.assertEqual(frames[-1]["type"], "done")
        self.assertTrue(frames[-1]["partial"])

    def test_legacy_cache_is_archived_once_with_version_marker(self):
        from app import speech
        old = self.cache / "old-entry.mp3"
        old.write_bytes(b"ID3old")
        speech.cache_path_for("hello", {"voice": "en-GB-SoniaNeural"}, "edge")
        marker = self.cache / ".cache-version"
        self.assertTrue(marker.exists())
        self.assertEqual(marker.read_text(encoding="utf-8").strip(), str(speech.CACHE_VERSION))
        self.assertFalse(old.exists())
        self.assertTrue((self.cache / "legacy" / "old-entry.mp3").exists())
        # After migration, new top-level cache files are left untouched.
        fresh = self.cache / "fresh-entry.mp3"
        fresh.write_bytes(b"ID3new")
        speech.cache_path_for("hello", {"voice": "en-GB-SoniaNeural"}, "edge")
        self.assertTrue(fresh.exists())
        self.assertFalse((self.cache / "legacy" / "fresh-entry.mp3").exists())

    def test_legacy_cache_promotes_equivalent_neutral_audio(self):
        from app import speech
        prof = speech.voice_profile("pixi", lang="en", tone="natural", pitch="+0Hz")
        prof["provider"] = "edge"
        prof["pitch"] = "+0Hz"
        prof["tone"] = "natural"
        text = "Neutral hello."
        digest = speech.legacy_cache_key(text, prof, "edge")
        old = self.cache / f"{digest}.mp3"
        old.write_bytes(b"ID3legacy-neutral")
        fake = _fake_edge_tts()
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            res = asyncio.run(speech.synthesize_prepared(text, prof))
        self.assertTrue(res["cached"])
        self.assertTrue(res["path"].exists())
        self.assertEqual(res["path"].read_bytes(), b"ID3legacy-neutral")
        self.assertEqual(len(fake.calls), 0)
        self.assertFalse(old.exists())
        self.assertFalse((self.cache / "legacy" / old.name).exists())

    def test_legacy_cache_stale_entry_is_dropped_and_regenerated_once(self):
        from app import speech
        prof = speech.voice_profile("pixi", lang="en")
        self.assertEqual(prof["tone"], "warm")
        text = "Stale hello."
        old_digest = speech.legacy_cache_key(text, prof, "edge")
        old = self.cache / f"{old_digest}.mp3"
        old.write_bytes(b"ID3legacy-stale")
        fake = _fake_edge_tts()
        with mock.patch.dict(sys.modules, {"edge_tts": fake}):
            first = asyncio.run(speech.synthesize_prepared(text, prof))
            second = asyncio.run(speech.synthesize_prepared(text, prof))
        self.assertFalse(first["cached"])
        self.assertTrue(first["path"].exists())
        self.assertEqual(len(fake.calls), 1)
        self.assertNotEqual(first["path"].read_bytes(), b"ID3legacy-stale")
        self.assertTrue(second["cached"])
        self.assertEqual(len(fake.calls), 1)
        self.assertFalse(old.exists())
        self.assertFalse((self.cache / "legacy" / old.name).exists())

    def test_legacy_cache_promotes_equivalent_sapi_audio_without_rerender(self):
        from app import speech
        prof = speech.voice_profile("sapi:Test Voice")
        text = "Laptop hello."
        digest = speech.legacy_cache_key(text, prof, "sapi")
        old = self.cache / f"sapi-{digest}.wav"
        old.write_bytes(b"RIFFlegacy")
        with mock.patch.object(speech, "render_sapi_wav",
                               side_effect=AssertionError("should not render")):
            res = asyncio.run(speech.synthesize_prepared(text, prof))
        self.assertTrue(res["cached"])
        self.assertEqual(res["path"].read_bytes(), b"RIFFlegacy")


class VoiceDspTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _tone_wav(self, path, freq=220.0, seconds=1.0, sr=22050):
        import numpy as np
        from app import voice_dsp
        t = np.arange(int(sr * seconds)) / sr
        data = 0.5 * np.sin(2 * np.pi * freq * t).reshape(-1, 1)
        voice_dsp.write_wav(path, data, sr)
        return path

    def _peak_freq(self, path):
        import numpy as np
        from app import voice_dsp
        data, sr = voice_dsp.read_wav(path)
        mono = data[:, 0]
        spec = np.abs(np.fft.rfft(mono * np.hanning(len(mono))))
        freqs = np.fft.rfftfreq(len(mono), 1.0 / sr)
        return float(freqs[int(np.argmax(spec))])

    def test_normalize_tone_aliases(self):
        from app import voice_dsp
        self.assertEqual(voice_dsp.normalize_tone("relaxed"), "warm")
        self.assertEqual(voice_dsp.normalize_tone("gentle"), "soft")
        self.assertEqual(voice_dsp.normalize_tone("expressive"), "bright")
        self.assertEqual(voice_dsp.normalize_tone("direct"), "crisp")
        self.assertEqual(voice_dsp.normalize_tone("unknown"), "natural")

    def test_pitch_shift_preserves_duration_and_moves_fundamental(self):
        from app import voice_dsp
        src = self._tone_wav(self.dir / "src.wav", freq=220.0)
        dst = self.dir / "shifted.wav"
        voice_dsp.process_file(src, dst, pitch_hz=20.0, tone="natural")
        before, sr = voice_dsp.read_wav(src)
        after, sr2 = voice_dsp.read_wav(dst)
        self.assertEqual(sr, sr2)
        self.assertEqual(len(before), len(after))
        self.assertLessEqual(float(abs(after).max()), 1.0)
        self.assertAlmostEqual(self._peak_freq(src), 220.0, delta=3.0)
        # +20 Hz maps through the 100 Hz range to ratio 1.20 -> ~264 Hz.
        self.assertAlmostEqual(self._peak_freq(dst), 264.0, delta=6.0)

    def test_wider_pitch_range_and_clamping(self):
        from app import speech, voice_dsp
        self.assertAlmostEqual(voice_dsp.pitch_ratio_for(24), 1.24, places=4)
        self.assertAlmostEqual(voice_dsp.pitch_ratio_for(-24), 0.76, places=4)
        # Pitch offsets clamp to +/-24 Hz before mapping into the ratio bounds.
        self.assertAlmostEqual(voice_dsp.pitch_ratio_for(100), 1.24, places=4)
        self.assertAlmostEqual(voice_dsp.pitch_ratio_for(-100), 0.76, places=4)
        self.assertGreaterEqual(voice_dsp.pitch_ratio_for(-100), voice_dsp.PITCH_RATIO_MIN)
        self.assertLessEqual(voice_dsp.pitch_ratio_for(100), voice_dsp.PITCH_RATIO_MAX)
        self.assertEqual(voice_dsp.PITCH_RATIO_MIN, 0.55)
        self.assertEqual(voice_dsp.PITCH_RATIO_MAX, 1.80)
        # Explicit/persona pitch is clamped to +/-24 Hz, mood shifts size stays modest.
        high = speech.voice_profile("pixi", persona={"id": "x", "voice_id": "pixi", "voice_pitch": 90})
        self.assertAlmostEqual(speech._parse_hz(high["pitch"]), 24.0, places=2)
        self.assertAlmostEqual(high["browser_pitch"], 1.24, places=3)
        low = speech.voice_profile("pixi", persona={"id": "x", "voice_id": "pixi", "voice_pitch": -90})
        self.assertAlmostEqual(speech._parse_hz(low["pitch"]), -24.0, places=2)
        self.assertAlmostEqual(low["browser_pitch"], 0.76, places=3)

    def test_persona_tone_and_pitch_override_profile_and_allow_explicit_override(self):
        from app import speech
        persona = {"id": "custom", "voice_id": "atlas", "voice_tone": "soft", "voice_pitch": -12}
        prof = speech.voice_profile(None, persona=persona, mood="excited")
        self.assertEqual(prof["tone"], "soft")
        # Persona pitch is the base; excited mood adds +2 Hz on top.
        self.assertAlmostEqual(speech._parse_hz(prof["pitch"]), -10.0, places=2)
        explicit = speech.voice_profile("atlas", persona=persona, tone="bright", pitch="+18Hz")
        self.assertEqual(explicit["tone"], "bright")
        self.assertEqual(explicit["pitch"], "+18Hz")
        self.assertAlmostEqual(explicit["browser_pitch"], 1.18, places=3)
        # Persona tone beats the built-in default tone, which beats mood style.
        self.assertEqual(speech.voice_profile("atlas")["tone"], "crisp")

    def test_mp3_audio_is_processed_and_keeps_duration(self):
        import numpy as np
        import soundfile as sf
        from app import voice_dsp
        sr = 22050
        t = np.arange(sr) / sr
        src = self.dir / "tone.mp3"
        dst = self.dir / "tone-out.mp3"
        sf.write(str(src), 0.4 * np.sin(2 * np.pi * 220 * t), sr,
                 format="MP3", subtype="MPEG_LAYER_III")
        voice_dsp.process_file(src, dst, pitch_hz=20.0, tone="warm")
        data, rate = sf.read(str(dst), always_2d=True)
        self.assertEqual(int(rate), sr)
        # MP3 framing may add a few samples; duration stays essentially the same.
        self.assertLess(abs(len(data) - sr), sr * 0.12)
        mono = data[:, 0] * np.hanning(len(data))
        spec = np.abs(np.fft.rfft(mono))
        freqs = np.fft.rfftfreq(len(mono), 1.0 / rate)
        peak = float(freqs[int(np.argmax(spec))])
        self.assertAlmostEqual(peak, 264.0, delta=10.0)

    def test_tone_presets_modify_audio_without_clipping(self):
        from app import voice_dsp
        src = self._tone_wav(self.dir / "src2.wav", freq=120.0, seconds=0.5)
        for tone in ("warm", "soft", "bright", "crisp"):
            dst = self.dir / f"{tone}.wav"
            voice_dsp.process_file(src, dst, pitch_hz=0.0, tone=tone)
            data, _ = voice_dsp.read_wav(dst)
            self.assertGreater(len(data), 0)
            self.assertLessEqual(float(abs(data).max()), 1.0)
        natural_dst = self.dir / "natural.wav"
        voice_dsp.process_file(src, natural_dst, pitch_hz=0.0, tone="natural")
        self.assertEqual(src.read_bytes(), natural_dst.read_bytes())
        warm_dst = self.dir / "warm.wav"
        self.assertNotEqual(src.read_bytes(), warm_dst.read_bytes())

    def test_tone_resolution_from_mood_and_explicit_override(self):
        from app import speech
        calm = speech.voice_profile("pixi", mood="calm")
        self.assertEqual(calm["tone"], "warm")
        explicit = speech.voice_profile("pixi", mood="calm", tone="crisp")
        self.assertEqual(explicit["tone"], "crisp")
        prof = speech.voice_profile("atlas")
        self.assertEqual(speech.public_profile(prof)["tone"], "crisp")

    def test_materialize_shaping_defaults_and_zero_pitch(self):
        from app import voice_dsp
        self.assertEqual(voice_dsp.default_shaping("pixi"), ("warm", 4.0))
        self.assertEqual(voice_dsp.default_shaping("mira"), ("soft", -3.0))
        self.assertEqual(voice_dsp.default_shaping("unknown"), ("natural", 0.0))
        self.assertEqual(voice_dsp.materialize_shaping("atlas", "", None),
                         ("crisp", -3.0))
        self.assertEqual(voice_dsp.materialize_shaping("atlas", "warm", 0),
                         ("warm", 0.0))
        self.assertEqual(voice_dsp.materialize_shaping("atlas", "", 99),
                         ("crisp", 24.0))


def config_get(name):
    from app import config
    return config


def app_limit():
    from app import config
    return config.TTS_CHUNK_CHARS



class SpeechApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.fake = _fake_edge_tts()
        self.patches = [
            mock.patch("app.config.TTS_CACHE", self.cache),
            mock.patch("app.config.TTS_PROVIDER", "auto"),
            mock.patch("app.speech.fish_api_key", return_value=""),
        ]
        for p in self.patches:
            p.start()
        self.sys_patch = mock.patch.dict(sys.modules, {"edge_tts": self.fake})
        self.sys_patch.start()

    def tearDown(self):
        self.sys_patch.stop()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_tts_endpoint_contract_and_persona_switching(self):
        from fastapi.testclient import TestClient
        from app import main as m
        client = TestClient(m.app)
        r1 = client.post("/api/tts", json={"text": "Hello PIXI.", "voice_id": "pixi", "lang": "en"})
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r1.headers.get("content-type"), "audio/mpeg")
        self.assertEqual(r1.headers.get("x-pixi-tts-provider"), "edge")
        self.assertTrue(r1.content.startswith(b"ID3"))
        r2 = client.post("/api/tts", json={"text": "Hello PIXI.", "voice_id": "atlas", "lang": "en"})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.headers.get("x-pixi-tts-cached"), "0")
        voices = [c["voice"] for c in self.fake.calls[-2:]]
        self.assertIn("en-GB-SoniaNeural", voices)
        self.assertIn("en-GB-ThomasNeural", voices)
        # Same request is served from cache.
        r3 = client.post("/api/tts", json={"text": "Hello PIXI.", "voice_id": "atlas", "lang": "en"})
        self.assertEqual(r3.headers.get("x-pixi-tts-cached"), "1")
        self.assertEqual(client.post("/api/tts", json={"text": "   "}).status_code, 400)

    def test_tts_provider_failure_returns_502(self):
        from fastapi.testclient import TestClient
        from app import main as m, speech
        client = TestClient(m.app)
        err = speech.SpeechError("down", code="provider_failed", status=502, provider="edge")
        with mock.patch.object(speech, "synthesize_prepared", side_effect=err):
            r = client.post("/api/tts", json={"text": "Hello.", "voice_id": "pixi", "lang": "en"})
        self.assertEqual(r.status_code, 502)

    def test_speech_plan_profiles_and_stream_endpoints(self):
        from fastapi.testclient import TestClient
        from app import main as m
        client = TestClient(m.app)
        prof = client.get("/api/speech/profiles").json()
        self.assertTrue(prof["ok"])
        self.assertIn("pixi", prof["profiles"])
        self.assertIn("atlas", prof["profiles"])
        self.assertIn("edge", prof["providers"])
        self.assertTrue(any(t["id"] == "warm" for t in prof["tones"]))
        self.assertTrue(any(p["id"] == "deep" and p["pitch_hz"] == -10 for p in prof["presets"]))
        self.assertEqual(prof["pitch_range"]["min"], -24)
        self.assertEqual(prof["pitch_range"]["max"], 24)
        plan = client.post("/api/speech/plan", json={
            "text": "First line. Second line with 42 items.", "voice_id": "mira",
            "lang": "en", "mood": "calm",
        }).json()
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["meta"]["voice"], "en-US-MichelleNeural")
        self.assertEqual(plan["meta"]["delivery_style"], "relaxed")
        self.assertGreaterEqual(plan["chunk_count"], 1)
        stream = client.post("/api/speech/stream", json={
            "text": "One sentence here. Another sentence follows.", "voice_id": "nova",
            "lang": "en", "beat_chars": 30,
        })
        self.assertEqual(stream.status_code, 200)
        frames = [json.loads(line) for line in stream.text.splitlines() if line.strip()]
        self.assertEqual(frames[0]["type"], "meta")
        chunks = [f for f in frames if f["type"] == "chunk"]
        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual([c["index"] for c in chunks], list(range(len(chunks))))
        self.assertEqual(frames[-1]["type"], "done")

    def test_media_compat_reuses_speech_provider_status(self):
        from app import media
        status = media.tts_provider_status()
        self.assertIn("edge", status)
        self.assertIn("fish", status)


class PersonaVoiceApiTests(unittest.TestCase):
    def setUp(self):
        from app import config, db
        self.tmp = tempfile.TemporaryDirectory()
        self.backups = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self.tmp.name, "persona_pixi.db")
        config.BACKUPS = Path(self.backups.name)
        db.init()
        from fastapi.testclient import TestClient
        from app import main as m
        self.client = TestClient(m.app)
        self.fake = _fake_edge_tts()
        self.sys_patch = mock.patch.dict(sys.modules, {"edge_tts": self.fake})
        self.sys_patch.start()
        self.cache_patch = mock.patch("app.config.TTS_CACHE", Path(self.tmp.name) / "tts")
        self.cache_patch.start()

    def tearDown(self):
        self.cache_patch.stop()
        self.sys_patch.stop()
        from app import config, db
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self.backups.cleanup()
        self.tmp.cleanup()

    def test_builtin_personas_seeded_with_tone_and_pitch(self):
        rows = {p["id"]: p for p in self.client.get("/api/personas").json()}
        self.assertEqual(rows["pixi"]["voice_tone"], "warm")
        self.assertEqual(float(rows["pixi"]["voice_pitch"]), 4.0)
        self.assertEqual(rows["atlas"]["voice_tone"], "crisp")
        self.assertEqual(float(rows["atlas"]["voice_pitch"]), -3.0)
        self.assertEqual(rows["nova"]["voice_tone"], "bright")
        self.assertEqual(float(rows["nova"]["voice_pitch"]), 10.0)

    def test_persona_create_and_update_persist_tone_and_pitch(self):
        created = self.client.post("/api/personas", json={
            "name": "Echo", "voice_id": "mira", "gender": "female",
            "voice_tone": "bright", "voice_pitch": 12,
        })
        self.assertEqual(created.status_code, 200, created.text)
        pid = created.json()["id"]
        self.assertEqual(created.json()["voice_tone"], "bright")
        self.assertEqual(float(created.json()["voice_pitch"]), 12.0)
        updated = self.client.put(f"/api/personas/{pid}", json={
            "name": "Echo", "voice_id": "mira", "voice_tone": "soft", "voice_pitch": -14,
        })
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["voice_tone"], "soft")
        self.assertEqual(float(updated.json()["voice_pitch"]), -14.0)
        # Values are clamped to the supported range.
        clamped = self.client.put(f"/api/personas/{pid}", json={
            "name": "Echo", "voice_id": "mira", "voice_tone": "warm", "voice_pitch": 99,
        }).json()
        self.assertEqual(float(clamped["voice_pitch"]), 24.0)
        # Speech plan resolves the persona tone/pitch from the database.
        plan = self.client.post("/api/speech/plan", json={
            "text": "Hello there.", "persona_id": pid, "voice_id": "mira", "lang": "en",
        }).json()
        self.assertEqual(plan["meta"]["tone"], "warm")
        self.assertEqual(plan["meta"]["pitch"], "+24Hz")

    def test_speech_plan_explicit_tone_and_pitch_override_persona(self):
        plan = self.client.post("/api/speech/plan", json={
            "text": "Hello there.", "persona_id": "pixi", "voice_id": "pixi",
            "lang": "en", "tone": "crisp", "pitch": "-8Hz",
        }).json()
        self.assertEqual(plan["meta"]["tone"], "crisp")
        self.assertEqual(plan["meta"]["pitch"], "-8Hz")

    def test_character_brief_preserves_zero_pitch_and_tone(self):
        from app import characters
        spec = characters._fallback_spec({
            "name": "Zero", "voice_tone": "soft", "voice_pitch": 0,
        })
        self.assertEqual(spec["voice_tone"], "soft")
        self.assertEqual(spec["voice_pitch"], 0.0)

    def test_custom_persona_blank_shaping_is_materialized_from_voice_defaults(self):
        # Creating with blank tone/null pitch stores the selected voice's defaults.
        created = self.client.post("/api/personas", json={
            "name": "Echo", "voice_id": "mira", "gender": "female",
            "voice_tone": "", "voice_pitch": None,
        })
        self.assertEqual(created.status_code, 200, created.text)
        pid = created.json()["id"]
        self.assertEqual(created.json()["voice_tone"], "soft")
        self.assertEqual(float(created.json()["voice_pitch"]), -3.0)
        # Explicit zero pitch is preserved, not treated as blank.
        zero = self.client.post("/api/personas", json={
            "name": "Zero", "voice_id": "pixi", "gender": "female",
            "voice_tone": "natural", "voice_pitch": 0,
        }).json()
        self.assertEqual(zero["voice_tone"], "natural")
        self.assertEqual(float(zero["voice_pitch"]), 0.0)
        # Blank/null on update materializes defaults for the chosen voice.
        updated = self.client.put(f"/api/personas/{pid}", json={
            "name": "Echo", "voice_id": "atlas", "voice_tone": "", "voice_pitch": None,
        }).json()
        self.assertEqual(updated["voice_tone"], "crisp")
        self.assertEqual(float(updated["voice_pitch"]), -3.0)

    def test_existing_custom_personas_backfill_blank_shaping_on_init(self):
        from app import db
        with db.connect() as conn:
            conn.execute(
                "insert into personas(id,name,voice_id,voice_tone,voice_pitch,created_at,updated_at) "
                "values(?,?,?,?,?,?,?)",
                ("custom-blank", "Blank", "atlas", "", None, db.now(), db.now()),
            )
            conn.execute(
                "insert into personas(id,name,voice_id,voice_tone,voice_pitch,created_at,updated_at) "
                "values(?,?,?,?,?,?,?)",
                ("custom-tuned", "Tuned", "mira", "warm", 6.0, db.now(), db.now()),
            )
            conn.execute(
                "insert into personas(id,name,voice_id,voice_tone,voice_pitch,created_at,updated_at) "
                "values(?,?,?,?,?,?,?)",
                ("custom-natural", "Natural", "klingon", "", None, db.now(), db.now()),
            )
        db.init()
        rows = {p["id"]: p for p in self.client.get("/api/personas").json()}
        self.assertEqual(rows["custom-blank"]["voice_tone"], "crisp")
        self.assertEqual(float(rows["custom-blank"]["voice_pitch"]), -3.0)
        # User-tuned values are never overwritten.
        self.assertEqual(rows["custom-tuned"]["voice_tone"], "warm")
        self.assertEqual(float(rows["custom-tuned"]["voice_pitch"]), 6.0)
        # Unknown/custom voice profiles fall back to natural/0 Hz.
        self.assertEqual(rows["custom-natural"]["voice_tone"], "natural")
        self.assertEqual(float(rows["custom-natural"]["voice_pitch"]), 0.0)

    def test_character_creation_materializes_blank_shaping(self):
        from app import characters, db
        spec = characters._fallback_spec({
            "name": "Blank", "voice_id": "mira", "voice_tone": "", "voice_pitch": None,
        })
        self.assertEqual(spec["voice_tone"], "soft")
        self.assertEqual(spec["voice_pitch"], -3.0)
        characters._upsert_persona(
            "char-blank", spec, {"avatar_img": ""}, ""
        )
        with db.connect() as conn:
            row = conn.execute(
                "select voice_tone, voice_pitch from personas where id='char-blank'"
            ).fetchone()
        self.assertEqual(row["voice_tone"], "soft")
        self.assertEqual(float(row["voice_pitch"]), -3.0)


if __name__ == "__main__":
    unittest.main()
