import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import config, personaplex


class PersonaPlexTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_dir = config.PERSONAPLEX_PROFILES_DIR
        config.PERSONAPLEX_PROFILES_DIR = Path(self._tmp.name)

    def tearDown(self):
        config.PERSONAPLEX_PROFILES_DIR = self._orig_dir
        self._tmp.cleanup()

    def test_official_18_voices_and_normalization(self):
        self.assertEqual(len(personaplex.VOICES), 18)
        self.assertEqual(personaplex.normalize_voice_prompt("NATF2"), "NATF2.pt")
        self.assertEqual(personaplex.normalize_voice_prompt("varm4.pt"), "VARM4.pt")
        self.assertEqual(personaplex.normalize_voice_prompt("", gender="male", name="Custom"), "NATM1.pt")
        self.assertEqual(personaplex.normalize_voice_prompt("", gender="female", name="Pixi"), "NATF2.pt")

    def test_system_tag_wrapping_matches_personaplex(self):
        wrapped = personaplex.wrap_with_system_tags("You are a wise and friendly teacher.")
        self.assertEqual(wrapped, "<system> You are a wise and friendly teacher. <system>")
        self.assertEqual(personaplex.wrap_with_system_tags(wrapped), wrapped)

    def test_per_user_local_isolation_user_a_vs_user_b(self):
        persona_a = {"id": "nova", "name": "Nova", "role": "Researcher", "system_prompt": "Private persona for User A."}
        persona_b = {"id": "nova", "name": "Nova", "role": "Chef", "system_prompt": "Private persona for User B."}
        prof_a = personaplex.sync_persona(persona_a, user_override="user_a")
        prof_b = personaplex.sync_persona(persona_b, user_override="user_b")
        self.assertNotEqual(prof_a["user_scope"], prof_b["user_scope"])
        personaplex.append_history("nova", "My secret project is Alpha", "Got it, Alpha.", user_override="user_a")

        loaded_a = personaplex.load_persona_profile(persona_a, user_override="user_a")
        loaded_b = personaplex.load_persona_profile(persona_b, user_override="user_b")
        self.assertEqual(len(loaded_a["history"]), 2)
        self.assertEqual(len(loaded_b["history"]), 0)
        self.assertIn("User A", loaded_a["text_prompt"])
        self.assertIn("User B", loaded_b["text_prompt"])
        self.assertNotIn("Alpha", str(loaded_b))

    def test_ws_url_format_matches_moshi_server(self):
        unified_url = personaplex.server_ws_url("NATF2.pt", "You enjoy having a good conversation.", seed=42, unified=True)
        self.assertIn("/ws/app?", unified_url)
        self.assertIn("voice_prompt=NATF2.pt", unified_url)
        self.assertIn("seed=42", unified_url)
        direct_url = personaplex.server_ws_url("NATF2.pt", "You enjoy having a good conversation.", seed=42, unified=False)
        self.assertIn("/api/chat?", direct_url)

    def test_colab_gateway_primary_routing_and_vision(self):
        from app import colab_gateway, grok, noca_provider
        with patch.object(colab_gateway, "is_vllm_ready", return_value=True), \
             patch.object(colab_gateway, "vllm_base_url", return_value="https://demo.trycloudflare.com/v1"), \
             patch.object(colab_gateway, "vllm_model", return_value="Qwen/Qwen2.5-VL-7B-Instruct"):
            cands = grok._candidates("main")
            self.assertTrue(cands)
            self.assertEqual(cands[0]["provider"], "colab")
            self.assertEqual(cands[0]["model"], "Qwen/Qwen2.5-VL-7B-Instruct")
            self.assertEqual(cands[0]["base"], "https://demo.trycloudflare.com/v1")

            noca_specs = noca_provider.ordered_specs()
            self.assertEqual(noca_specs[0], "colab/auto")
            self.assertTrue(noca_provider._is_vision_spec("colab/auto"))
            prov, mid = noca_provider._split_spec("colab/auto")
            self.assertEqual(prov, "colab")
            self.assertEqual(mid, "Qwen/Qwen2.5-VL-7B-Instruct")

    async def test_light_converse_uses_pinned_prompt_and_saves_local_history(self):
        persona = {"id": "pixi", "name": "Pixi", "role": "Companion", "gender": "female", "system_prompt": "Warm, witty desktop companion."}
        mock_complete = AsyncMock(return_value={"content": "Hey there! Good to see you.", "model": "test-model"})
        with patch.object(personaplex.grok, "complete_chain", mock_complete):
            res = await personaplex.converse(persona, "Hey Pixi!", user_override="alice")
        self.assertTrue(res["ok"])
        self.assertEqual(res["engine"], "personaplex")
        self.assertEqual(res["mode"], "light")
        self.assertEqual(res["voice_prompt"], "NATF2.pt")
        self.assertIn("Good to see you", res["reply"])
        # Confirm history persisted locally for alice only
        loaded_alice = personaplex.load_persona_profile(persona, user_override="alice")
        loaded_bob = personaplex.load_persona_profile(persona, user_override="bob")
        self.assertEqual(len(loaded_alice["history"]), 2)
        self.assertEqual(len(loaded_bob["history"]), 0)


if __name__ == "__main__":
    unittest.main()
