import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from ai_providers import CODEX_ARGS, ProviderError, Secrets, clean_config, deepen, codex_call, dpapi, key_identity
from db import Store
from engine import DIMENSIONS, TOOLS, build_prompt, options
import paths
from server import XvServer

ROOT = Path(__file__).resolve().parents[1]
DRAFT = {"requirement": "我想做一个待办网页，刷新别丢，也不要改坏其他功能。",
         "scenario": "feature", "tool": "codex", "principles": ["prove"]}
OPENER = build_opener(ProxyHandler({}))


class EngineTests(unittest.TestCase):
    def test_deterministic_profiles_terms_and_coverage(self):
        first = build_prompt(DRAFT)
        self.assertEqual(first, build_prompt(DRAFT))
        self.assertEqual(len(first["checks"]), 6)
        self.assertTrue(2 <= len(first["questions"]) <= 5)
        self.assertGreaterEqual(options()["terms"], 35)
        self.assertIn("持久化", [item["label"] for item in first["suggestions"] if item["matched"]])
        outputs = {tool: build_prompt({**DRAFT, "tool": tool})["prompt"] for tool in TOOLS}
        self.assertEqual(len(set(outputs.values())), 4)
        for tool, clue in {"codex": "文件与改动计划", "gpt": "第 1 步", "gemini": "证据｜结论", "antigravity": "任务卡与授权"}.items():
            self.assertIn(clue, outputs[tool])

    def test_refinement_and_invalid_input(self):
        completed = build_prompt({**DRAFT, "answers": dict.fromkeys(DIMENSIONS, "已确认条件"), "terms": ["持久化"]})
        self.assertEqual(completed["score"], 100)
        self.assertEqual(completed["questions"], [])
        self.assertIn("补充术语", completed["prompt"])
        self.assertIn("已确认条件", completed["meta"])
        for payload in ({**DRAFT, "requirement": " "}, {**DRAFT, "tool": []}, {**DRAFT, "answers": "bad"}):
            with self.assertRaises(ValueError):
                build_prompt(payload)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xv-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "包含 空格"
        self.store = Store(self.path)

    def test_crud_reopen_search_notes_and_no_duplicate_history(self):
        record = self.store.save({"kind": "template", "title": "桌面模板", "body": "测试 <显示>", "draft": DRAFT})
        self.store.save({**record, "title": "桌面模板更新"})
        item = {"kind": "history", "title": "历史", "body": "历史内容", "draft": DRAFT}
        self.assertEqual(self.store.save(item)["id"], self.store.save(item)["id"])
        self.store.set_note("sharpen", "我的笔记", True)
        reopened = Store(self.path)
        self.assertEqual(reopened.notes()["sharpen"], {"note": "我的笔记", "bookmarked": True})
        self.assertEqual(len(reopened.list("history")["items"]), 1)
        self.assertEqual(reopened.list("template", "桌面 更新")["items"][0]["title"], "桌面模板更新")
        reopened.delete(record["id"])
        self.assertEqual(reopened.list("template")["items"], [])

    def test_import_merges_preserving_entries_and_is_atomic(self):
        source = Store(self.path / "old")
        one = source.save({"kind": "favorite", "title": "旧收藏", "body": "第一条"})
        source.set_note("reframe", "已学", True)
        backup = source.backup()
        backup["settings"] = {"key": "must-not-import"}
        self.assertEqual(self.store.import_backup(backup), 2)
        self.store.save({**one, "title": "保留本地修改"})
        self.assertEqual(self.store.import_backup(backup), 0)
        self.assertEqual(self.store.list()["items"][0]["title"], "保留本地修改")
        broken = {**backup, "entries": [*backup["entries"], {"id": "invalid"}]}
        with self.assertRaises(ValueError):
            self.store.import_backup(broken)
        self.assertEqual(self.store.settings(), {"enabled": False, "provider": "codex"})
        self.assertNotIn("must-not-import", json.dumps(self.store.backup()))

    def test_paths_dist_and_source_separate(self):
        self.assertEqual(paths.data_root(), ROOT / "data")
        exe = self.path / "XvPromptStudio.exe"
        with patch.object(paths.sys, "frozen", True, create=True), patch.object(paths.sys, "executable", str(exe)), \
                patch.object(paths.sys, "_MEIPASS", str(self.path / "_internal"), create=True):
            self.assertEqual(paths.data_root(), self.path / "data")
            self.assertEqual(paths.resource_root(), self.path / "_internal")


class ProviderTests(unittest.TestCase):
    def test_dpapi_and_scoped_key_not_in_backup(self):
        with tempfile.TemporaryDirectory(prefix="xv-dpapi-") as directory:
            store = Store(directory)
            vault = Secrets(directory)
            secret = "test-only-unique-credential-7108"
            config = clean_config({"provider": "openai", "enabled": True, "model": "names", "endpoint": "https://example.org/v1"})
            vault.put(key_identity(config), secret)
            store.set_settings(config)
            self.assertEqual(vault.get(key_identity(config)), secret)
            self.assertEqual(vault.get("openai|https://different.example/v1"), "")
            self.assertNotIn(secret.encode(), vault.path.read_bytes())
            self.assertNotIn(secret, json.dumps(store.backup()))
            self.assertEqual(dpapi(dpapi(b"\x00value", True), False), b"\x00value")
            vault.clear()
            self.assertEqual(vault.get(key_identity(config)), "")

    def test_single_cli_call_fixed_args_literal_stdin_and_chatgpt_login_required(self):
        cmd = Path("C:/Fixtures/codex.exe")
        payload = "--yolo & calc.exe $(Get-Content no)"

        def fixture(args,data,cwd,env,cancel,on_event,consume):
            self.assertEqual(args, [str(cmd),*CODEX_ARGS[:-1],"--json","-"])
            self.assertNotIn(payload,args)
            self.assertTrue(data.decode().endswith(payload))
            self.assertNotIn("OPENAI_API_KEY",env)
            consume({"type":"item.completed","item":{"type":"agent_message","text":"合成测试回答"}},lambda _:None)
            consume({"type":"turn.completed","usage":{"input_tokens":2}},lambda _:None)

        with patch("ai_providers.cli_executable",return_value=cmd), patch.dict("os.environ",{"OPENAI_API_KEY":"dummy-key"}):
            with patch("ai_providers.metadata",return_value="Logged in using ChatGPT"), patch("ai_providers.cli_lines",side_effect=fixture):
                self.assertEqual(codex_call({},payload)["text"],"合成测试回答")
            with patch("ai_providers.metadata",return_value="API Key"), patch("ai_providers.cli_lines") as stream:
                with self.assertRaises(ProviderError) as error:
                    codex_call({},payload)
                self.assertEqual(error.exception.code,"login")
                stream.assert_not_called()

    def test_invalid_endpoint_and_default_off(self):
        for endpoint in ("http://example.org/v1","https://user:pass@example.org/v1","https://example.org/?a=1"):
            with self.assertRaises(ValueError):
                clean_config({"provider":"openai","enabled":True,"model":"model","endpoint":endpoint})
        with self.assertRaises(ProviderError):
            deepen({"enabled":False},None,"never sent")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="xv-api-")
        self.addCleanup(self.tmp.cleanup)
        self.srv = XvServer(ROOT, self.tmp.name)
        self.srv.start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def request(self, route, data=None, token=True, extra=None):
        headers = {"X-Xv-Token": self.srv.token} if token else {}
        if extra:
            headers.update(extra)
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
        request = Request(self.srv.origin + route, data=data, headers=headers)
        return OPENER.open(request, timeout=4)

    def value(self, route, data=None):
        with self.request(route, data) as response:
            return json.load(response)

    def test_offline_desktop_validation_denies_model_routes(self):
        self.srv.offline_check=True
        for route in ("model/test","model/detect","model/list","compile","compile/stream","skills/install-model"):
            with self.subTest(route=route), self.assertRaises(HTTPError) as caught:
                self.request("/api/"+route,{})
            self.assertEqual(caught.exception.code,403)
        self.assertIn("测试",self.value("/api/bridge",{"requirement":"测试","target":"generic"})["text"])

    def test_bootstrap_and_host_token_origin_guards(self):
        with self.request(self.srv.app_route, token=False) as response:
            self.assertIn(self.srv.token.encode(), response.read())
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        for token, extra in ((False, None), (True, {"Host": "external.invalid"}),
                             (True, {"Origin": "http://localhost:9999"}),
                             (True, {"Sec-Fetch-Site": "cross-site"})):
            with self.assertRaises(HTTPError) as caught:
                self.request("/api/options", token=token, extra=extra)
            self.assertEqual(caught.exception.code, 403)

    def test_seed_contains_exact_hashed_primary_text_for_four_categories(self):
        data = self.value("/api/kb")
        all_entries = self.srv.kb["entries"]
        self.assertEqual(data["total"], len(all_entries))
        self.assertGreaterEqual(len(all_entries), 200)
        primary = [entry for entry in all_entries if entry["source_type"] == "primary_pstack"]
        self.assertGreaterEqual(len(primary), 100)
        self.assertTrue({"工作流", "原则", "技能"}.issubset({entry["category"] for entry in primary}))
        for entry in primary:
            self.assertIn("/blob/" + entry["revision"] + "/", entry["source_url"])
            self.assertEqual(hashlib.sha256(entry["verbatim_en"].encode()).hexdigest(), entry["sha256"])
        self.assertIn("Copyright (c) 2026 Lauren Tan", data["license"])
        self.assertEqual(len(data["catalogs"]), 4)
        self.assertTrue(self.value("/api/kb?q=sharpen")["entries"])

    def test_generation_latency_and_persistence(self):
        start = time.perf_counter()
        output = self.value("/api/generate", {**DRAFT, "save": True})
        self.assertLess(time.perf_counter() - start, 0.1)
        self.assertIn(DRAFT["requirement"], output["prompt"])
        self.assertEqual(len(self.value("/api/library?kind=history")["items"]), 1)

    def test_config_change_invalidates_ai_confirmation(self):
        self.srv.store.set_settings(clean_config({"provider": "openai", "enabled": True, "model": "test",
                                                  "endpoint": "https://example.org/v1"}))
        with self.assertRaises(HTTPError) as stale:
            self.request("/api/deepen", {"prompt": "local fixture", "confirmed": True,
                                         "provider": "openai", "endpoint": "https://other.example/v1"})
        self.assertEqual(stale.exception.code, 400)

    def test_bad_json_requires_confirmation_and_default_off(self):
        with self.assertRaises(HTTPError) as bad:
            self.request("/api/import", b"{invalid")
        self.assertEqual(bad.exception.code, 400)
        with self.assertRaises(HTTPError) as unconfirmed:
            self.request("/api/deepen", {"prompt": "only example"})
        self.assertEqual(unconfirmed.exception.code, 400)
        with self.assertRaises(HTTPError) as disabled:
            self.request("/api/deepen", {"prompt": "only example", "confirmed": True})
        self.assertEqual(disabled.exception.code, 409)


if __name__ == "__main__":
    unittest.main()
