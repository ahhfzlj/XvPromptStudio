"""Synthetic tests only. No model account, CLI or HTTP call required."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase,skipUnless
from unittest.mock import Mock,patch

from ai_providers import codex_environment,ProviderError,CliAdapter
from compiler import compile_request
from local_route import route
from optimizer_context import skill_catalog
from skills_store import SkillsStore
from test_xv008a import upload


class WeeklyTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=SkillsStore(Path(__file__).resolve().parents[1],tmp.name)
        self.addCleanup(self.store.close)

    def test_intent_over_subject(self):
        pairs=[
            ("画一个在雨夜窗边发呆的芙宁娜","xv-anime"),
            ("让芙宁娜的这张图更有孤独感","xv-anime"),
            ("分析芙宁娜为什么感到孤独","xv-analysis"),
            ("帮我写芙宁娜的角色介绍","xv-writing"),
            ("开发一个二次元壁纸管理软件","xv-engineering"),
            ("帮我写一篇关于开发壁纸软件的文章","xv-writing"),
            ("开发一个写故事的软件","xv-engineering"),
            ("分析程序启动特别慢的原因","xv-performance"),
            ("我想做一个智能调度skill的通用提示词优化工具","xv-engineering"),
        ]
        for raw,key in pairs:
            with self.subTest(raw=raw):
                chosen=route(raw,"generic","auto",self.store.list())["selected"]
                self.assertEqual(chosen[0]["id"],key)
                if key!="xv-anime":
                    self.assertFalse(any(x["id"]=="xv-anime" for x in chosen))

    def test_stable_prefix_and_dedup(self):
        rows=self.store.list()
        self.assertEqual(skill_catalog(rows),skill_catalog(rows[::-1]+rows))
        prefixes=set()
        for raw in ["画一个人，必须保留窗户","写一封邮件，100字"]:
            def mock(prompt,resources):
                self.assertEqual(json.loads(prompt.split("\n\n",1)[1])["original"],raw)
                prefixes.add(prompt.split('"explicit_constraints":')[0])
                return '{"compiled_prompt":"完成"}'
            compile_request(None,mock,raw,skills=self.store)
        self.assertEqual(len(prefixes),1)
        self.assertIn("available_skills",prefixes.pop())

    def test_budget_and_exact_input(self):
        raw="请保留"+("甲"*6400)+"，不要删结尾"
        revision="补充修改"+"乙"*1500
        rows=[dict(self.store.list()[0],id=f"id-{n}",description="例"*850) for n in range(40)]
        store=Mock()
        store.list.return_value=rows
        store.semantic=None
        def mock(prompt,resources):
            data=json.loads(prompt.split("\n\n",1)[1])
            self.assertEqual(data["original"],raw)
            self.assertEqual(data["revision_instruction"],revision)
            self.assertLess(len(resources.items),len(rows))
            self.assertGreaterEqual(resources.remaining_tokens,2048)
            return '{"compiled_prompt":"测试"}'
        result=compile_request(None,mock,raw,skills=store,instruction=revision)
        self.assertTrue(result["trace"]["text_budget"]["notes"])
        with self.assertRaisesRegex(ValueError,"未截断"):
            compile_request(None,mock,raw+"甲"*100)

    def test_oversize_tool_result_never_declared(self):
        upload(self.store,"huge","大"*20000)
        def mock(prompt,resources):
            response=resources.invoke("read_skill",{"skill_id":"huge"})
            self.assertIn("预算",response["error"])
            resources.deliver()
            return '{"compiled_prompt":"测试","skill_ids":["huge"]}'
        result=compile_request(None,mock,"查资料",skills=self.store)
        self.assertEqual(result["activated_skills"],[])
        self.assertEqual(result["skill_ids"],[])
        self.assertTrue(result["trace"]["text_budget"]["notes"])

    @skipUnless(os.name=="nt","Windows proxy selection")
    def test_local_proxy_only(self):
        with patch("urllib.request.getproxies_registry") as registry:
            for address in ["http://remote.invalid:80","http://x:y@127.0.0.1:88","http://localhost:99999"]:
                registry.return_value={"https":address}
                self.assertNotIn("HTTPS_PROXY",codex_environment({}))
            registry.return_value={"https":"http://127.0.0.1:7897"}
            self.assertIn("127.0.0.1",codex_environment({})["NO_PROXY"])
            self.assertNotIn("HTTPS_PROXY",codex_environment({"codex_network":"direct"}))

    def test_timeout_message_without_cli(self):
        def simulate(args,payload,cwd,env,cancel,on_event,consume):
            consume({"type":"turn.started"},lambda _:None)
            raise ProviderError(code="timeout")
        with patch("ai_providers.cli_lines",side_effect=simulate):
            with self.assertRaisesRegex(ProviderError,"等待模型首个响应，直连"):
                CliAdapter({"provider":"codex","codex_network":"direct"},"fake.exe").generate("test")
