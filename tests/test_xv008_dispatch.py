"""Verify that every enabled Skill stays discoverable across dispatch stages."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from html import unescape
import json

from compiler import compile_request
from optimizer_context import FlowReference, options, preview
from retriever import Knowledge
from skills_store import SkillsStore
from test_xv008a import selected, upload

ROOT = Path(__file__).resolve().parents[1]


def call_catalog(data):
    return json.loads(unescape(data["catalog"].split("\n",1)[1].rsplit("\n",1)[0])) if data.get("catalog") else []


class DispatchTests(TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="xv008-dispatch-")
        self.addCleanup(work.cleanup)
        self.store = SkillsStore(ROOT,work.name)
        self.flow = FlowReference(ROOT,work.name)
        seed = json.loads((ROOT/"assets/seed_kb.json").read_text(encoding="utf-8"))
        self.knowledge = Knowledge(seed,work.name)
        self.addCleanup(self.knowledge.db.close)
        self.body = "专业规则原始段落。\r\n"*180 + "段末完整正文。"
        self.reference = "参考原文保持完整。\n"*90+"参考的最后一句。"
        self.ref_path = "references/field-notes.md"
        upload(self.store,"specialist",self.body,{self.ref_path:self.reference})
        upload(self.store,"inactive","已停用正文只用于检测隔离。")
        self.store.enable("inactive",False,False)
        for number in range(8):
            upload(self.store,"supplement-"+str(number),"未选 Skill 不应在模型请求中出现。")

    def compile(self,low,replies=None,auto=True):
        calls=[]
        def model(prompt,*,resources):
            message,body=prompt.split("\n\n",1)
            context=json.loads(body)
            calls.append((message,context))
            if auto:
                self.assertNotIn("inactive",resources.items)
                self.assertEqual(len(call_catalog(context)),len(self.store.list())-1)
                resources.invoke("read_skill",dict(skill_id="image-prompting"))
                full=resources.invoke("read_skill",dict(skill_id="specialist"))
                self.assertTrue(full["content"].endswith(self.body))
                ref=resources.invoke("read_skill_reference",dict(skill_id="specialist",path=self.ref_path))
                self.assertEqual(ref["content"],self.reference)
                for path in ("../outside.md","scripts/ignored.py"):
                    self.assertIn("error",resources.invoke("read_skill_reference",dict(skill_id="specialist",path=path)))
                resources.deliver()
            return json.dumps({"compiled_prompt":"低对比明暗。","skill_ids":["specialist"] if auto else [],
                               "contributions":{"specialist":"低对比"}})
        result=compile_request(self.knowledge,model,"画面需要压低左侧明暗，让人物背影占主导。","google_flow",
                               optimization={"low_cost_first":low,"auto_match_skills":auto},
                               skills=self.store,flow=self.flow)
        return result,calls

    def test_cost_flag_does_not_change_any_discovery_selection_or_load_boundary(self):
        catalogs=[]
        for low in (True,False):
            with patch.object(self.store,"instructions",wraps=self.store.instructions) as read:
                result,calls=self.compile(low)
            self.assertEqual(len(calls),1)
            self.assertEqual(read.call_count,2)
            self.assertNotIn("未选 Skill 不应",str(calls))
            catalogs.append(call_catalog(calls[0][1]))
            trace=result["trace"]["skills_trace"]
            self.assertEqual(len(trace["discoverable"]),len(self.store.list())-1)
            self.assertEqual(len(trace["installed"]),len(self.store.list()))
            self.assertEqual(len(trace["excluded"]),len(self.store.list())-3)
            self.assertEqual(trace["declared"],["specialist"])
            self.assertEqual([r["id"] for r in trace["selected"]],["image-prompting","specialist"])
            self.assertTrue(all(f["complete"] and f["delivered"] for f in trace["loaded_instructions"]))
            self.assertEqual([r["path"] for r in trace["loaded_references"] if r["delivered"]],[self.ref_path])
            self.assertEqual(result["rejected_ids"],2)
            self.assertTrue(result["trace"]["contributions"][0]["verified"])
        self.assertEqual(*catalogs)

    def test_auto_matching_off_keeps_inventory_without_claiming_model_discovery(self):
        result,calls=self.compile(True,{"optimization":{"compiled_prompt":"用低对比留白衬出主体。"}},auto=False)
        trace=result["trace"]["skills_trace"]
        self.assertEqual(len(calls),1)
        self.assertNotIn("catalog",calls[0][1])
        self.assertEqual(trace["discoverable"],[])
        self.assertEqual(trace["selected"],[])
        self.assertGreater(len(trace["installed"]),len(trace["enabled"]))
        self.assertEqual(trace["excluded"],[])

    def test_preview_reports_full_model_visibility_without_increasing_word_matching(self):
        data=preview(self.store,"单句", "generic",options())
        self.assertEqual(len(data["preselected_skills"]),0)
        self.assertEqual(data["discoverable_count"],len(self.store.list())-1)
        self.assertIn("按语义自主发现",data["notice"])

    def test_disabled_after_routing_stays_selected_but_is_not_loaded(self):
        def call(prompt,*,resources):
            self.store.enable("specialist",False,False)
            self.assertIn("error",resources.invoke("read_skill",dict(skill_id="specialist")))
            return '{"compiled_prompt":"仅保留原始请求与细节。"}'
        with patch.object(self.store,"instructions",wraps=self.store.instructions) as read:
            result=compile_request(self.knowledge,call,"处理边缘","generic",skills=self.store)
        read.assert_not_called()
        trace=result["trace"]["skills_trace"]
        self.assertEqual(trace["selected"][0]["id"],"specialist")
        self.assertEqual(trace["activated"],[])
        self.assertIn("变更",trace["loaded_instructions"][0]["status"])
        self.assertFalse(trace["loaded_instructions"][0]["complete"])
