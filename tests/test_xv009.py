"""XV-009 read-only protocol, native provider contracts and isolated recovery."""
import json
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urlsplit
from agent_tools import Resources, mcp_session
from compiler import compile_request
from provider_http import HttpAdapter,ProviderError
from server import XvServer

ROOT=Path(__file__).resolve().parents[1]


class NativeTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory(prefix="xv009-tests-")
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.app=XvServer(ROOT,self.root/"live")
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.knowledge.db.close)
        self.r=Resources(self.app.knowledge,self.app.skills,self.app.flow,platform="google_flow")

    def test_mcp_security_and_tools(self):
        with mcp_session(self.r) as (url,token):
            parts=urlsplit(url)
            def post(method,params,**headers):
                conn=HTTPConnection(parts.hostname,parts.port,timeout=3)
                body=json.dumps(dict(id=1,jsonrpc="2.0",method=method,params=params))
                conn.request("POST","/mcp",body,{"Content-Type":"application/json","Authorization":"Bearer "+token,**headers})
                response=conn.getresponse()
                data=response.read()
                conn.close()
                return response.status,json.loads(data) if response.status==200 else {}
            for bad in [dict(Host="localhost"),dict(Origin="null"),dict(Authorization="")]:
                self.assertEqual(post("tools/list",{},**bad)[0],403)
            self.assertEqual(post("initialize",{})[1]["result"]["capabilities"],{"tools":{}})
            tools=post("tools/list",{})[1]["result"]["tools"]
            self.assertEqual(len(tools),5)
            self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
            self.assertTrue(post("tools/call",dict(name="shell",arguments={}))[1]["result"]["isError"])
            self.assertFalse(post("tools/call",dict(name="read_knowledge",arguments=dict(card_id="teach")))[1]["result"]["isError"])
            self.r.deliver(require_confirmation=True)
            self.assertFalse(self.r.events[-1]["delivered"])
            self.r.confirm_mcp(dict(tool="read_knowledge",status="completed",arguments=dict(card_id="teach")))
            self.r.deliver(require_confirmation=True)
            self.assertTrue(self.r.events[-1]["delivered"])

    def test_out_of_order_mcp_confirmation(self):
        for args in ({"wrong":"key"},{"card_id":"teach"},{"card_id":"sharpen"}):
            self.r.invoke("read_knowledge",args)
        self.r.confirm_mcp(dict(tool="read_knowledge",arguments={"card_id":"sharpen"},status="completed"))
        self.r.confirm_mcp(dict(tool="read_knowledge",arguments={"wrong":"key"},status="failed"))
        self.r.deliver(require_confirmation=True)
        self.assertEqual([event["delivered"] for event in self.r.events],[False,False,True])

    def test_full_knowledge_and_hash(self):
        for key in ("teach","sharpen","correct"):
            self.assertEqual(self.r.invoke("search_knowledge",dict(query=key))[0]["card_id"],key)
            card=self.r.invoke("read_knowledge",dict(card_id=key))
            for field in ("verbatim_en","why_it_works","core_mechanism","example_text","anti_pattern","source_url","sha256"):
                self.assertEqual(card[field],self.app.knowledge.get(key)[field])
            self.assertTrue(card["license"])
        self.app.knowledge.cards["teach"]["sha256"]="0"*64
        self.assertIn("SHA-256",self.r.invoke("read_knowledge",dict(card_id="teach"))["error"])

    def test_ids_must_be_delivered_and_disjoint(self):
        def reply(prompt,resources):
            resources.invoke("read_skill",dict(skill_id="image-prompting"))
            resources.invoke("read_knowledge",dict(card_id="teach"))
            resources.deliver()
            resources.invoke("read_knowledge",dict(card_id="sharpen"))
            return json.dumps(dict(compiled_prompt="示例",knowledge_ids=["teach","sharpen","image-prompting","xxx","teach"],
                skill_ids=["image-prompting","teach"],contributions={"image-prompting":"示例","teach":"缺失引文"}))
        result=compile_request(self.app.knowledge,reply,"示例",skills=self.app.skills,optimization={"allow_methods":True})
        self.assertEqual(result["knowledge_ids"],["teach"])
        self.assertEqual(result["skill_ids"],["image-prompting"])
        self.assertEqual(result["rejected_ids"],5)
        self.assertEqual([x["verified"] for x in result["trace"]["contributions"]],[False,True])
        self.assertEqual(sum(x["reason"]=="ID 类型混淆" for x in result["trace"]["rejected"]),2)

    def test_direct_and_isolation(self):
        def reply(prompt,resources):
            self.assertFalse(resources.tools)
            self.assertNotIn("available_skills",prompt)
            self.assertNotIn("knowledge_guide",prompt)
            return '{"compiled_prompt":"记录"}'
        for options in ({"provider":"antigravity"},{"tools_disabled":True}):
            result=compile_request(self.app.knowledge,reply,"示例",skills=self.app.skills,**options)
            self.assertIn("无工具",result["conflict_notes"][0])

    def test_native_provider_conversations(self):
        for name in ("claude","gemini","openai","deepseek","ollama"):
            with self.subTest(name=name):
                requests=[]
                def exchange(url,headers,body,consume,**kwargs):
                    wire=json.dumps(body)
                    requests.append(wire)
                    first=len(requests)==1
                    self.assertIn("read_skill",wire)
                    if not first:
                        self.assertIn("CC0-1.0",wire)
                    tool="read_skill"
                    args=dict(skill_id="image-prompting")
                    if name=="claude":
                        part=dict(type="tool_use",name=tool,id="A",input=args) if first else dict(type="text",text="ok")
                        return dict(content=[part],stop_reason="tool_use" if first else "end_turn",usage={"input_tokens":7})
                    if name=="gemini":
                        part=dict(functionCall=dict(name=tool,args=args),thoughtSignature="signature") if first else dict(text="ok")
                        if not first:
                            self.assertIn("signature",wire)
                        return dict(candidates=[dict(content=dict(role="model",parts=[part]))],usageMetadata={"promptTokenCount":7})
                    msg=dict(role="assistant",content="" if first else "ok")
                    if first:
                        msg.update(tool_calls=[dict(id="A",type="function",function=dict(name=tool,
                            arguments=args if name=="ollama" else json.dumps(args)))])
                    if name=="ollama":
                        self.assertTrue(url.endswith("/api/chat"))
                        return dict(message=msg,prompt_eval_count=7)
                    return dict(choices=[dict(message=msg,finish_reason="tool_calls" if first else "stop")],usage={"prompt_tokens":7})
                adapter=HttpAdapter(dict(provider=name,endpoint="https://example.invalid",model="test"),"dummy",exchange)
                answer=adapter.generate("rewrite",resources=self.r)
                self.assertEqual(len(requests),2)
                self.assertEqual(answer["text"],"ok")
                self.assertEqual(answer["usage"]["input_tokens"],14)
                self.assertTrue(self.r.events[-1]["delivered"])
                self.assertNotIn("signature",str(answer))

    def test_provider_rejection_is_explicit(self):
        adapter=HttpAdapter(dict(provider="openai",endpoint="https://example.invalid",model="test"),"",
                            lambda *a,**kw:{"error":"tools not supported"})
        with self.assertRaisesRegex(ProviderError,"无工具模式"):
            adapter.generate("request",resources=self.r)

    def test_backup_and_rollback_in_isolation(self):
        app=self.app
        legacy=app.store.save_compile("旧任务","generic",{"compiled_prompt":"旧版","selected_kb_ids":["teach"]})
        app.skills.enable("image-prompting",False,False)
        app.preferences.change(dict(action="save",title="颜色",description="蓝",scope="静物",confirmed=True))
        app.privacy.put("test","offline-dummy")
        backup=app.store.backup()
        def hashes(folder):
            return {p.name:sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
        before=hashes(self.root/"live")
        copytree(self.root/"live",self.root/"backup")
        app.store.save_compile("增量","generic",{"compiled_prompt":"新版","trace":{"tools":[]}})
        copytree(self.root/"backup",self.root/"restored")
        self.assertEqual(before,hashes(self.root/"restored"))
        with XvServer(ROOT,self.root/"restored") as restored:
            self.assertEqual(restored.store.backup(),backup)
            self.assertEqual(restored.store.compile_run(legacy)["result"]["compiled_prompt"],"旧版")
            self.assertFalse(restored.skills.item("image-prompting")["enabled"])
            self.assertEqual(restored.preferences.read()["items"][0]["title"],"颜色")
            self.assertEqual(restored.privacy.get("test"),"offline-dummy")
            restored.knowledge.db.close()
