"""XV-008A contracts for semantic routing, lossless contextual reads and traces."""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.request import Request, urlopen

from compiler import compile_request
from optimizer_context import FlowReference
from retriever import Knowledge
from server import XvServer
from skills_store import SkillsStore

ROOT = Path(__file__).resolve().parents[1]


def selected(name, refs=()):
    return {"id":name,"reason":"语义判断所需的专业知识","references":list(refs)}


def upload(store, name, body, extra=None):
    doc = f"---\nname: {name}\ndescription: A botanical field notebook for specimen labelling.\nlicense: CC0-1.0\n---\n" + body
    merged = {"SKILL.md":doc,**(extra or {})}
    review = store.preview_import({"files":[{"path":relative,"base64":base64.b64encode(value.encode()).decode()}
                                            for relative,value in merged.items()]})
    return store.confirm(review["review_id"])


class SemanticTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="xv008a-test-")
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.store = SkillsStore(ROOT,self.directory)
        self.flow = FlowReference(ROOT,self.directory)
        self.kb = Knowledge(json.loads((ROOT/"assets/seed_kb.json").read_text(encoding="utf-8")),self.directory)
        self.addCleanup(self.kb.db.close)
        self.requests = []
        self.route = {"domain":"image","confidence":.96,"intent":"作为屏幕背景的叙事插画","skills":[]}
        self.answer = {}
        self.refined = {}

    def provider(self,prompt,*,resources):
        instructions,material = prompt.split("\n\n",1)
        data = json.loads(material)
        self.requests.append((instructions,data))
        self.loaded=[]
        for row in self.route["skills"] + self.answer.get("resource_requests",[]):
            for path in ["SKILL.md",*row["references"]]:
                args={"skill_id":row["id"]}
                if path!="SKILL.md":
                    args["path"]=path
                self.loaded.append(resources.invoke("read_skill" if path=="SKILL.md" else "read_skill_reference",args))
        if data["target"]=="Google Flow":
            resources.invoke("read_platform_reference",{"platform":"google_flow"})
        resources.deliver()
        reply={"compiled_prompt":data["original"],"skill_ids":[r["id"] for r in self.route["skills"]],
               **self.answer,**self.refined}
        return {"text":json.dumps(reply,ensure_ascii=False),"model":"fixture","provider":"codex",
                "billing":"subscription","usage":{"input_tokens":81,"output_tokens":19,"cache_hit_tokens":12}}

    def compile(self,raw,target="generic",knobs=None):
        return compile_request(self.kb,self.provider,raw,target,optimization=knobs,skills=self.store,flow=self.flow)

    def test_implicit_domain_activates_unlisted_lexical_preview(self):
        self.route["skills"] = [selected("wallpaper-composition",["references/desktop-wallpaper-电脑壁纸.md"])]
        raw = "芙宁娜靠在深夜车窗旁，左边给应用快捷方式留出空间，画面里有孤独感。"
        with patch.object(self.store,"instructions",wraps=self.store.instructions) as body, \
             patch.object(self.store,"reference",wraps=self.store.reference) as reference:
            result = self.compile(raw)
        self.assertEqual(result["trace"]["skills_trace"]["preselected"],[])
        self.assertEqual(result["optimization"]["domain"],"auto")
        self.assertEqual([row["id"] for row in result["activated_skills"]],["wallpaper-composition"])
        self.assertEqual(body.call_count,1)
        self.assertEqual(reference.call_count,1)
        dispatch = self.requests[0][1]
        self.assertIn("<available_skills>",dispatch["catalog"])
        self.assertIn("google-flow-image",dispatch["catalog"])
        self.assertNotIn("skill_resources",dispatch)
        self.assertNotIn("先确定一处主焦点",dispatch["catalog"])

    def test_model_receives_exact_long_body_and_reference(self):
        body = "\r\n起点\r\n" + "保留全段的专业说明。\r\n"*140 + "独立尾规则\r\n"
        ref = "# 原样读取\r\n" + "参考内容保持完整。\r\n"*70 + "参考尾句。\n"
        upload(self.store,"proof-lossless",body,{"references/field-notes.md":ref})
        self.route["skills"] = [selected("proof-lossless",["references/field-notes.md","scripts/ignored.py","../other.md"])]
        self.answer["applied_instructions"] = [
            {"id":"proof-lossless","source":"references/field-notes.md","guidance":"实际参考了记录结构。"},
            {"id":"nonexistent","source":"SKILL.md","guidance":"不应被确认。"},
        ]
        result = self.compile("记录标本采集位置")
        files={row["path"]:row["content"] for row in self.loaded if "content" in row}
        self.assertTrue(files["SKILL.md"].startswith("---"))
        self.assertTrue(files["SKILL.md"].endswith(body))
        self.assertEqual(files["references/field-notes.md"],ref)
        self.assertEqual(len(result["trace"]["rejected"]),2)
        self.assertEqual(sum(item["complete"] for item in result["loaded_resources"]),2)
        self.assertEqual(len(result["applied_instructions"]),1)
        self.assertEqual(result["trace"]["context_tokens"]["skill_references"]>0,True)

    def test_oversize_resource_is_omitted_with_explicit_trace(self):
        upload(self.store,"oversized",("字"*64001))
        self.route["skills"] = [selected("oversized")]
        result=self.compile("示例")
        self.assertNotIn("skill_resources",self.requests[-1][1])
        self.assertEqual(result["trace"]["skills_trace"]["selected"][0]["id"],"oversized")
        self.assertEqual(result["activated_skills"],[])
        self.assertEqual(result["matched_skills"],[])
        self.assertIn("安全容量",result["loaded_resources"][0]["status"])
        self.assertFalse(result["loaded_resources"][0]["complete"])

    def test_low_confidence_can_request_missing_specialty(self):
        self.route.update(confidence=.28,skills=[])
        request = selected("google-flow-image",["references/local-refinement.md"])
        self.answer.update(resource_requests=[request,request,selected("made-up")])
        self.refined.update(compiled_prompt="短句保留主题，主要受光处使用哑光层次。")
        result = self.compile("潮湿窗边要安静，不要发亮的皮肤。")
        self.assertEqual([item["stage"] for item in result["trace"]["calls"]],
                         ["agent"])
        self.assertIn("google-flow-image",self.requests[0][1]["catalog"])
        self.assertNotIn("skill_resources",self.requests[0][1])
        self.assertEqual(len(result["loaded_resources"]),4)
        self.assertEqual(result["rejected_ids"],1)
        self.assertIn("哑光",result["compiled_prompt"])

    def test_no_empty_router_call_and_no_engineering_card_in_image(self):
        for switched_off in (True,False):
            self.requests.clear()
            if not switched_off:
                for item in self.store.list():
                    self.store.enable(item["id"],False,False)
            knobs = {"auto_match_skills":not switched_off,"domain":"image","intensity":"deep"}
            result = self.compile("雨后玻璃温室，均匀细雨。",knobs=knobs)
            self.assertEqual(result["model_calls"],1)
            system,data = self.requests[0]
            self.assertNotIn("只读预览方案",system)
            self.assertNotIn("对外可达性",system)
            self.assertNotIn("catalog",data)
            self.assertNotIn("methods",data)
            self.assertNotIn("knowledge_guide",data)
            self.assertFalse(result["trace"]["knowledge_trace"]["read"])

    def test_long_form_has_no_old_cap_and_diagnosis_keeps_secondary_fields(self):
        raw = "雨夜画面原稿。\n" + "保留右侧窗户与自然光。不更改原有比例。\n"*110
        polished = "保留右侧窗户与自然光。" + "柔和过渡。"*400
        self.answer = {"compiled_prompt":polished,"diagnosis":{"logic_conflicts":["窗影和漫射光重叠"]}}
        result = self.compile(raw,knobs={"intensity":"deep","domain":"image"})
        self.assertEqual(result["compiled_prompt"],polished)
        self.assertGreater(len(polished),1900)
        self.assertLess(len(polished),len(raw))
        self.assertEqual(result["diagnosis"]["logic_conflicts"],["窗影和漫射光重叠"])
        self.assertIn("原文已好就少改",self.requests[-1][0])

    def test_cost_and_verified_strategy_are_distinct(self):
        self.answer.update(flow_strategy={"model":"Nano Banana 99","outputs":"x900","composition":"让窗光在左侧淡出。"})
        result = self.compile("雨夜肖像","google_flow",{"include_strategy":True})
        self.assertEqual(result["flow_strategy"],{"构图与光色":"让窗光在左侧淡出。"})
        self.assertEqual(result["provider_usage"]["usage"]["cache_hit_tokens"],12)
        self.assertEqual([call["input_tokens"] for call in result["trace"]["calls"]],[81])
        self.assertGreater(result["trace"]["context_tokens"]["platform_reference"],0)
        self.assertNotIn("Nano Banana 99",result["compiled_prompt"])


class RouteTraceTests(TestCase):
    def test_seven_provider_profiles_share_route_and_persist_trace(self):
        providers = ("codex","antigravity","deepseek","openai","gemini","claude","ollama")
        with TemporaryDirectory(prefix="xv008a-http-") as directory, XvServer(ROOT,directory) as app:
            app.start()
            def generate(config,vault,prompt,**kwargs):
                request = json.loads(prompt.split("\n\n",1)[1])
                r=kwargs["resources"]
                if config["provider"]!="antigravity":
                    r.invoke("read_skill",{"skill_id":"image-prompting"})
                    r.deliver()
                output={"compiled_prompt":"保留窗边人物，光线来自路灯。","diagnosis":{"vague_parts":["人物轮廓"]}}
                return {"text":json.dumps(output,ensure_ascii=False),"provider":config["provider"],
                        "billing":"local","usage":{"input_tokens":20,"output_tokens":10}}

            try:
                with patch("server.generate",side_effect=generate):
                    for name in providers:
                        app.store.set_settings({"provider":name,"enabled":True,"model":"fixture","endpoint":""})
                        headers = {"Content-Type":"application/json","X-Xv-Token":app.token}
                        body = {"requirement":"人物在雨夜窗边","provider":name,"model":"fixture","target":"generic",
                                "confirmed":True,"operation":"trace-"+name}
                        with urlopen(Request(app.origin+"/api/compile",json.dumps(body).encode(),headers),timeout=7) as r:
                            result=json.load(r)
                        saved=app.store.compile_run(result["id"])["result"]
                        self.assertEqual(saved["trace"],result["trace"])
                        self.assertEqual(saved["provider_usage"]["provider"],name)
                        paths=[f["path"] for f in saved["trace"]["skills_trace"]["loaded_files"]]
                        self.assertEqual(paths,[] if name=="antigravity" else ["SKILL.md"])
                        self.assertEqual(len(saved["trace"]["calls"]),1)
            finally:
                app.shutdown()
