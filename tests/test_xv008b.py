"""XV-008B image boundaries, dispatch, preferences and cancellation."""
import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import patch
from urllib.request import Request, urlopen
from uuid import uuid4

from PIL import Image

from ai_providers import CliAdapter, clean_config
from compiler import compile_request
from provider_http import HttpAdapter
from provider_transport import ProviderError
from server import XvServer
from visual_feedback import attachments, visual_request, checked_visual_output, CAUSES, MB

ROOT = Path(__file__).resolve().parents[1]


def sample(format_name="PNG"):
    stream = BytesIO()
    Image.new("RGB",(36,21),"red").save(stream,format_name)
    return {"mime":"image/"+format_name.lower(),"data":base64.b64encode(stream.getvalue()).decode(),
            "name":"../test.bin","role":"背景"}


class AttachmentTests(TestCase):
    def test_magic_integrity_and_limits(self):
        for fmt in ("PNG","JPEG","WEBP"):
            image = attachments({"images":[sample(fmt)]},False)[0]
            self.assertEqual((image.metadata["width"],image.metadata["height"]),(36,21))
            self.assertEqual(image.metadata["name"],"test.bin")
            self.assertNotIn("data",image.metadata)
        valid = sample()
        for row in (dict(valid,mime="image/jpeg"),dict(valid,data="MZ"),dict(valid,data=valid["data"][:28]),
                    dict(valid,data="a"*(8*MB+1)),dict(valid,mime="image/svg+xml"),
                    dict(valid,data=base64.b64encode(b"MZevil").decode())):
            with self.assertRaises(ValueError):
                attachments({"images":[row]},False)
        for count,feedback in ((5,False),(3,True),(0,True)):
            with self.assertRaises(ValueError):
                attachments({"images":[valid]*count},feedback)

    def test_http_wire_payloads(self):
        images = attachments({"images":[sample(),sample("JPEG")]},False)
        for name in ("openai","gemini","claude","ollama"):
            adapter = HttpAdapter({"model":"test","provider":name,"endpoint":"http://localhost"},"")
            path,body = adapter.request("test",images)
            if name=="openai":
                self.assertEqual(body["messages"][1]["content"][1]["image_url"]["url"],
                                 "data:image/png;base64,"+images[0].encoded())
            elif name=="claude":
                self.assertEqual(body["messages"][0]["content"][0]["source"]["media_type"],"image/png")
            elif name=="gemini":
                self.assertEqual(body["contents"][0]["parts"][1]["inlineData"]["data"],images[0].encoded())
            else:
                self.assertEqual(body["images"],[file.encoded() for file in images])
            self.assertIn(images[1].encoded(),json.dumps(body))

    def test_codex_cleanup_after_error_and_isolation(self):
        images = attachments({"images":[sample()]},False)
        paths = []
        def observe(args,payload,cwd,*rest):
            self.assertIn("features.shell_tool=false",args)
            self.assertEqual(args[args.index("--sandbox")+1],"read-only")
            path=Path(args[args.index("--image")+1])
            paths.append(path)
            self.assertEqual(path.parent,cwd.parent)
            self.assertEqual(path.read_bytes(),images[0].content)
            raise ProviderError(code="cancelled")
        with patch("ai_providers.cli_lines",side_effect=observe), self.assertRaises(ProviderError):
            CliAdapter({"provider":"codex","model":"test"},"codex.exe").generate("test",images=images)
        self.assertFalse(paths[0].exists())

    def test_no_silent_fallback(self):
        data={"images":[sample()]}
        for provider in ("deepseek","antigravity","unknown"):
            with self.assertRaisesRegex(ValueError,"文字"):
                visual_request(data,provider,False)
            context,_=visual_request(dict(data,text_only=True),provider,False)
            self.assertEqual(context["vision"],"text_only")
            self.assertIn("文字",checked_visual_output({},context)["vision_notice"])
        context,_=visual_request(data,"codex",False)
        with self.assertRaises(ProviderError):
            checked_visual_output({},context)

    def test_required_diagnosis_and_preservation(self):
        visual={"mode":"feedback","vision":"text_only"}
        reply={"feedback_causes":{key:"未证实" for key in CAUSES},"preserve":"窗景",
               "preference_suggestions":["一","二","三"]}
        self.assertEqual(checked_visual_output(reply,visual)["feedback"]["suggestions"],["一","二"])
        with self.assertRaises(ProviderError):
            checked_visual_output(dict(reply,preserve=""),visual)
        for key in CAUSES:
            with self.assertRaises(ProviderError):
                checked_visual_output(dict(reply,feedback_causes={**reply["feedback_causes"],key:""}),visual)


class FeedbackTests(TestCase):
    def setUp(self):
        temp=TemporaryDirectory(prefix="xv008b-isolated-")
        self.addCleanup(temp.cleanup)
        self.app = XvServer(ROOT,Path(temp.name))
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.knowledge.db.close)
        self.prefs = self.app.preferences
        self.entry={"action":"save","title":"材质","description":"偏好哑光陶土","scope":"静物","confirmed":True}

    def test_controls_and_confirmed_crud(self):
        with self.assertRaises(ValueError):
            self.prefs.change(dict(self.entry,confirmed=False))
        item=self.prefs.change(self.entry)["items"][0]
        self.assertEqual(self.prefs.active(),[item])
        self.prefs.change(dict(self.entry,id=item["id"],title="表面"))
        self.assertEqual(self.prefs.active()[0]["title"],"表面")
        self.prefs.change({"action":"master","enabled":False,"confirmed":True})
        self.assertFalse(self.prefs.active())
        self.prefs.change({"action":"master","enabled":True,"confirmed":True})
        self.prefs.change({"action":"toggle","enabled":False,"id":item["id"],"confirmed":True})
        self.assertFalse(self.prefs.active())
        with self.assertRaises(ValueError):
            self.prefs.change({"action":"delete","id":item["id"]})
        self.prefs.change({"action":"delete","id":item["id"],"confirmed":True})
        self.assertFalse(self.prefs.read()["items"])

    def test_no_preference_in_nonvisual_requests_and_conflict(self):
        self.prefs.change(self.entry)
        for domain in ("coding","writing","learning","general","image"):
            calls=[]
            def model(prompt,*,resources):
                calls.append(prompt)
                return json.dumps({"compiled_prompt":"保留镜面光泽","conflict_notes":["遵从本次镜面光泽要求"]})
            result=compile_request(self.app.knowledge,model,"这次必须保留镜面光泽",optimization={"domain":domain},
                                   preferences=self.prefs)
            trace=result["trace"]["aesthetic_preferences"]
            self.assertEqual(trace["estimated_tokens"]>0,domain=="image")
            self.assertEqual("偏好哑光陶土" in calls[0],domain=="image")
            if domain=="image":
                self.assertIn("用户本次明确要求始终优先",calls[0])
                self.assertIn("镜面光泽",result["conflict_notes"][0])
                self.assertIn("镜面光泽",result["compiled_prompt"])

    def test_feedback_roundtrip_and_cancel(self):
        app=self.app
        app.store.set_settings(clean_config({"enabled":True,"provider":"codex","model":"test"}))
        parent=app.store.save_compile("画静物","google_flow",{"compiled_prompt":"窗边茶杯","domain":"image",
                                      "reference_context":{"summary":["黄色图案"]}})
        app.start()
        self.addCleanup(app.shutdown)
        def post(route,data):
            req=Request(app.origin+"/api/"+route,json.dumps(data).encode(),
                        {"Content-Type":"application/json","X-Xv-Token":app.token})
            with urlopen(req,timeout=10) as response:
                return response.read().decode()
        entered=threading.Event()
        def model(config,secrets,prompt,images=(),cancel=None,**kwargs):
            context=json.loads(prompt.split("\n\n",1)[1])
            self.assertEqual(len(images),1)
            self.assertIn("黄色图案",prompt)
            self.assertIn("catalog",context)
            kwargs["resources"].invoke("read_skill",{"skill_id":"image-prompting"})
            kwargs["resources"].deliver()
            if context["revision_instruction"]=="取消":
                entered.set()
                self.assertTrue(cancel.wait(5))
            return {"text":json.dumps({"compiled_prompt":"只改图案，保留窗景。","preserve":"窗景",
                "feedback_causes":{key:"证据待确认" for key in CAUSES},"image_summary":["红色茶杯"],
                "preference_suggestions":["表面哑光"]})}
        payload={"mode":"feedback","revision_id":parent,"instruction":"只改图案","images":[sample()],
                 "provider":"codex","model":"test","confirmed":True,"operation":uuid4().hex}
        with patch("server.generate",side_effect=model):
            result=json.loads(post("compile",payload))
            self.assertEqual(set(result["feedback"]["causes"]),set(CAUSES))
            self.assertIn("保留窗景",result["compiled_prompt"])
            trace=result["trace"]["skills_trace"]
            for key in ("installed","enabled","preselected","discoverable","selected","excluded",
                        "loaded_instructions","loaded_references"):
                self.assertIn(key,trace)
            self.assertFalse(self.prefs.read()["items"])
            saved=app.store.compile_run(result["id"])["result"]
            self.assertNotIn(payload["images"][0]["data"],json.dumps(saved))
            self.assertEqual(saved["images"][0]["width"],36)
            payload.update(operation=uuid4().hex,instruction="取消")
            events=[]
            worker=threading.Thread(target=lambda:events.append(post("compile/stream",payload)))
            worker.start()
            self.assertTrue(entered.wait(4))
            post("cancel",{"operation":payload["operation"]})
            worker.join(6)
            self.assertIn("cancelled",events[0])
            self.assertEqual(len(app.store.list("history")["items"]),2)
