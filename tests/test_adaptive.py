"""Integration coverage for progressive agent discovery and resource isolation."""
import base64
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from pathlib import Path

from compiler import bridge, compile_request
from skills_store import SkillsStore
from local_route import route

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = [
    '芙宁娜一个人坐在雨夜窗边，显得很孤独','帮我画一个穿着白裙的少女',
    '让这个软件看起来更高级','帮我写一封给老师的请假邮件',
    '这个程序运行起来特别慢','做手机壁纸，16:9，不要文字',
    '帮我写一个Python脚本批量重命名文件','帮我分析芙宁娜为什么孤独'
]


class AdaptiveTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.skills = SkillsStore(ROOT,folder.name)
        self.addCleanup(self.skills.close)

    def test_never_preload_knowledge(self):
        kb=Mock(spec=[])
        def model(prompt,resources):
            self.assertNotIn("knowledge_guide",prompt)
            self.assertNotIn("read_knowledge",resources.tools)
            self.assertNotIn("search_knowledge",resources.tools)
            self.assertFalse(resources.cards)
            return '{"compiled_prompt":"成品"}'
        for raw in SAMPLES:
            for fast in (False,True):
                with self.subTest(raw=raw,fast=fast):
                    config={"local_first":fast}
                    result=compile_request(kb,model,raw,optimization=config,skills=self.skills)
                    self.assertEqual(result["knowledge_ids"],[])
                    self.assertNotIn("知识方法",bridge(kb,raw,"generic",optimization=config,skills=self.skills))
        self.assertFalse(kb.mock_calls)

    def test_server_without_seed_or_skills(self):
        from server import XvServer
        with TemporaryDirectory() as folder:
            server=XvServer(folder,folder)
            try:
                self.assertEqual(server.skills.list(),[])
                self.assertEqual(server.knowledge.cards,{})
                self.assertIn("直接表达",bridge(server.knowledge,"直接表达","generic",skills=server.skills))
            finally:
                server.server_close()

    def test_empty_install_and_no_library(self):
        def model(prompt,resources):
            self.assertFalse(resources.tools)
            self.assertNotIn("available_skills",prompt)
            return '{"compiled_prompt":"保持原文","skill_ids":["fake"]}'
        result=compile_request(None,model,"保持原文")
        self.assertEqual(result["skill_ids"],[])
        self.assertEqual(result["compiled_prompt"],"保持原文")

    def test_novel_domain_and_two_skills(self):
        body="""---
name: herbarium
description: 制作植物标本采集记录。
license: CC0-1.0
metadata:
  domain: botany
  examples: 记录这株兰花的采集位置
---
专属正文：记录采集编号和地点。"""
        files={"SKILL.md":body,"references/field.md":"野外记录参考"}
        review=self.skills.preview_import({"files":[{"path":p,"base64":base64.b64encode(v.encode()).decode()}
                                                      for p,v in files.items()]})
        self.skills.confirm(review["review_id"])
        self.assertEqual(route("记录这株兰花的采集位置","generic","auto",self.skills.list())["selected"][0]["id"],"herbarium")
        def model(prompt,resources):
            self.assertIn("herbarium",prompt)
            self.assertIn("botany",prompt)
            self.assertNotIn("专属正文",prompt)
            self.assertNotIn("references/field.md",prompt)
            for key in ("herbarium","xv-writing"):
                item=resources.invoke("read_skill",{"skill_id":key})
                if key=="herbarium":
                    self.assertEqual(item["references"],["references/field.md"])
            resources.deliver()
            return json.dumps({"compiled_prompt":"写一封含采集编号的信","skill_ids":["herbarium","xv-writing"],
                               "contributions":{"herbarium":"采集编号","xv-writing":"写一封"}})
        result=compile_request(None,model,"给馆长写信说明这株兰花在哪里发现",skills=self.skills)
        self.assertEqual(len(result["skill_ids"]),2)
        self.assertTrue(all(row["verified"] for row in result["trace"]["contributions"]))
        self.skills.enable("herbarium",False,False)
        self.assertNotIn("herbarium",bridge(None,"记录这株兰花的采集位置","generic",skills=self.skills))

    def test_fast_complementary(self):
        selected=route("帮我画一张二次元桌面壁纸","generic","auto",self.skills.list())["selected"]
        self.assertEqual({row["id"] for row in selected},{"wallpaper-composition","xv-anime"})
