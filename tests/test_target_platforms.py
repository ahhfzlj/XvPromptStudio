"""Target platform options and legacy gpt/gemini compatibility checks."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import ai_providers
import compiler
from retriever import Knowledge
from server import XvServer

ROOT = Path(__file__).resolve().parents[1]
SEED = json.loads((ROOT / "assets/seed_kb.json").read_text(encoding="utf-8"))
OPENER = build_opener(ProxyHandler({}))


def stub_model(prompt, *, resources=None):
    return json.dumps({
        "compiled_prompt": "整理后的本地工具提示词，刷新后保留数据。",
        "intent_summary": "本地工具需求",
        "knowledge_ids": [],
        "skill_ids": [],
        "key_differences": ["明确验证条件"],
        "learned_terms": [],
    }, ensure_ascii=False)


class TargetPlatformTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="xv-targets-")
        self.addCleanup(self.temp.cleanup)
        self.knowledge = Knowledge(SEED, self.temp.name)
        self.addCleanup(self.knowledge.db.close)

    def test_targets_order_excludes_gpt_and_gemini(self):
        self.assertEqual(
            list(compiler.TARGETS.items()),
            [
                ("generic", "通用助手"),
                ("codex", "Codex"),
                ("antigravity", "Antigravity"),
                ("google_flow", "Google Flow"),
            ],
        )
        self.assertNotIn("gpt", compiler.TARGETS)
        self.assertNotIn("gemini", compiler.TARGETS)
        self.assertNotIn("gpt", compiler.HINT)
        self.assertNotIn("gemini", compiler.HINT)

    def test_model_provider_gemini_is_preserved(self):
        self.assertIn("gemini", ai_providers.PROVIDERS)
        self.assertIn("gemini", ai_providers.KEYS)
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn('<option value="gemini">Google Gemini API</option>', html)

    def test_legacy_targets_fallback_safely_in_compiler(self):
        for legacy in ("gpt", "gemini"):
            seen_targets = []

            def capture(prompt, *, resources=None):
                payload = json.loads(prompt.split("\n\n", 1)[1])
                seen_targets.append(payload["target"])
                return stub_model(prompt, resources=resources)

            result = compiler.compile_request(self.knowledge, capture, "写一份周报提纲", target=legacy)
            self.assertEqual(seen_targets, ["通用助手"])
            self.assertTrue(result["compiled_prompt"])

            meta = compiler.bridge(self.knowledge, "写一份周报提纲", target=legacy)
            self.assertIn("目标工具：通用助手", meta)

        for bogus in ("", "unknown_ai", None, 123):
            with self.assertRaises(ValueError):
                compiler.compile_request(self.knowledge, stub_model, "写一份周报提纲", target=bogus)
            with self.assertRaises(ValueError):
                compiler.bridge(self.knowledge, "写一份周报提纲", target=bogus)


class TargetPlatformApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="xv-targets-api-")
        self.addCleanup(self.temp.cleanup)
        self.app = XvServer(ROOT, self.temp.name)
        self.app.start()
        self.addCleanup(self.app.knowledge.db.close)
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)

    def api(self, route, payload=None):
        headers = {"X-Xv-Token": self.app.token}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        req = Request(self.app.origin + "/api/" + route, data=body, headers=headers)
        with OPENER.open(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_providers_endpoint_lists_only_four_targets_in_order(self):
        data = self.api("providers")
        self.assertEqual(
            list(data["targets"].items()),
            [
                ("generic", "通用助手"),
                ("codex", "Codex"),
                ("antigravity", "Antigravity"),
                ("google_flow", "Google Flow"),
            ],
        )

    def test_legacy_targets_in_api_and_saved_history_revisions(self):
        for legacy in ("gpt", "gemini"):
            preview = self.api("skills/preview", {"requirement": "画一张雨夜街景", "target": legacy})
            self.assertIn("discoverable_count", preview)
            bridged = self.api("bridge", {"requirement": "整理会议纪要", "target": legacy})
            self.assertIn("目标工具：通用助手", bridged["text"])

        with self.assertRaises(HTTPError) as err:
            self.api("skills/preview", {"requirement": "整理会议纪要", "target": "not-a-platform"})
        self.assertEqual(err.exception.code, 400)

        # Simulate legacy compile_runs saved under gpt and gemini before removal.
        self.app.store.set_settings({"provider": "codex", "enabled": True, "cli_path": "codex.exe"})
        settings = self.api("settings")
        for legacy in ("gpt", "gemini"):
            run_id = self.app.store.save_compile(
                "做一个记账小工具",
                legacy,
                {"compiled_prompt": "旧版优化结果", "intent_summary": "记账", "domain": "coding"},
            )
            revision = self.api("revision?id=" + run_id)
            self.assertEqual(revision["target"], "generic")

            def fake_generate(config, secrets, prompt, cancel=None, on_event=None, images=(), resources=None):
                payload = json.loads(prompt.split("\n\n", 1)[1])
                self.assertEqual(payload["target"], "通用助手")
                return {
                    "text": stub_model(prompt, resources=resources),
                    "model": "fixture-model",
                    "provider": "codex",
                    "billing": "subscription",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }

            with patch("server.generate", side_effect=fake_generate):
                refined = self.api("compile", {
                    "revision_id": run_id,
                    "instruction": "再简短一点",
                    "operation": "op" + legacy + "123456",
                    "confirmed": True,
                    "provider": settings["provider"],
                    "endpoint": settings.get("endpoint", ""),
                    "model": settings.get("model", ""),
                    "config_version": settings["config_version"],
                })
            self.assertEqual(refined["target"], "generic")
            self.assertTrue(refined["compiled_prompt"])


if __name__ == "__main__":
    unittest.main()
