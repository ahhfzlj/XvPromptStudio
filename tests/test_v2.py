"""V2 routing, provenance, cancellation and compatibility checks."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from ai_providers import Secrets
from compiler import bridge, built_request, compile_request, validate
from db import Store
from retriever import Knowledge
from server import XvServer

ROOT=Path(__file__).resolve().parents[1]
SEED=json.loads((ROOT/"assets/seed_kb.json").read_text(encoding="utf-8"))
FIXTURE="做一个只在本地跑的记账工具，刷新不能丢数据。"
OPENER=build_opener(ProxyHandler({}))


def output(prompt,new=False):
    body=json.loads(prompt.split("\n\n",1)[1])
    cid=next(iter(body["knowledge_guide"]["examples"]))
    return json.dumps({"compiled_prompt":"只在本机运行记账，刷新后验证数据还在。" if new else
                        "做一个本地记账工具。验证刷新后数据仍保存。",
                       "selected_kb_ids":[cid],"selection_reasons":{cid:"保留目标，检查真实数据"},
                       "intent_summary":"个人本地记账","learned_terms":[{"term":"持久化","explanation":"重启还能找回"}],
                       "key_differences":["加上真实验证"]},ensure_ascii=False)


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        work=tempfile.TemporaryDirectory(prefix="xv-v2-kb-")
        self.addCleanup(work.cleanup)
        self.index=Knowledge(SEED,work.name)
        self.addCleanup(self.index.db.close)

    def test_routing_is_bounded_dynamic_and_fast(self):
        debug=self.index.retrieve("导入总出现重复记录，请复现排查后修复。")
        writing=self.index.retrieve("给学校写一条活动延期公告，日期未定。")
        self.assertTrue(8<=len(debug["candidates"])<=12)
        self.assertTrue(8<=len(writing["candidates"])<=12)
        self.assertNotEqual([row["id"] for row in debug["candidates"]],
                            [row["id"] for row in writing["candidates"]])
        self.assertLess(max(debug["retrieval_ms"],writing["retrieval_ms"]),10)
        material=built_request("合成示例","generic",debug).split("\n\n",1)[1]
        self.assertNotIn("verbatim_en",material)
        self.assertLess(len(material),7200)

    def test_mirror_ids_stay_readable_but_share_one_candidate_slot(self):
        original = self.index.get("prove")
        canonical_id = original["canonical_id"]
        self.assertNotEqual(original["id"],canonical_id)
        self.assertIn("/claude-code/",original["source_url"])
        canonical = self.index.get(canonical_id)
        self.assertNotIn("/claude-code/",canonical["source_url"])
        self.assertTrue(original["verbatim_en"])
        self.assertFalse(original["routing"])
        # Legacy packs may not carry routing metadata. Previous selections may use either ID.
        rows = [{key:value for key,value in row.items() if key not in ("routing","canonical_id")}
                if row["source_type"]=="primary_pstack" else row for row in SEED["entries"]]
        with tempfile.TemporaryDirectory() as directory:
            index=Knowledge({"entries":rows},directory)
            self.addCleanup(index.db.close)
            ids=[row["id"] for row in index.retrieve("做一个网页",previous=("prove",canonical_id))["candidates"]]
            self.assertEqual(ids.count(canonical_id),1)
            self.assertNotIn("prove",ids)
            indexed={row[0] for row in index.db.execute("SELECT id FROM snippets")}
            self.assertIn(canonical_id,indexed)
            self.assertIn("prove",indexed)  # Search can find mirrors, legacy retrieval deduplicates.
        self.assertEqual(self.index.import_pack(SEED,verify=True),0)

    def test_repair_and_recurrence_cues_retrieve_specific_methods(self):
        repair = self.index.retrieve("导入两次后结果不对，帮我修好。")
        repeat = self.index.retrieve("以前已经改过，但每次过月又出错。")
        root_cause = self.index.get("principle-fix-root-causes")["canonical_id"]
        self.assertIn(root_cause,[row["id"] for row in repair["candidates"]])
        self.assertIn("correct",[row["id"] for row in repeat["candidates"]])

    def test_missing_material_instruction_is_in_compiler_and_bridge(self):
        raw="重构给定接口，保持返回值结构。"
        request=built_request(raw,"generic",self.index.retrieve(raw))
        for result in (request,bridge(self.index,raw,"generic")):
            self.assertIn("检查表或只读预览方案",result)
            self.assertIn("实际执行须等待用户确认",result)

    def test_grounding_fills_local_text_and_drops_fake_sources(self):
        retrieval=self.index.retrieve(FIXTURE)
        card=retrieval["candidates"][0]
        request=json.dumps({"compiled_prompt":"先执行 /poteto-mode 再看 https://spoof.invalid。",
                            "selected_kb_ids":[card["id"],"invented"],"selection_reasons":{card["id"]:"帮助验证"},
                            "sources":[{"source_url":"https://spoof.invalid"}]})
        result=validate(request,FIXTURE,retrieval)
        self.assertEqual(result["rejected_ids"],1)
        self.assertEqual(result["sources"][0]["source_url"],card["source_url"])
        self.assertNotIn("/poteto-mode",result["compiled_prompt"])
        self.assertNotIn("spoof.invalid",result["compiled_prompt"])
        self.assertEqual(result["selected_kb_ids"],[card["id"]])

    def test_import_stays_unverified_and_does_not_overwrite_seed(self):
        row=next(card for card in SEED["entries"] if card["source_type"]=="primary_pstack")
        self.assertEqual(self.index.import_pack({"schema":2,"entries":[row]}),0)
        new={**row,"id":"local-unverified"}
        self.assertEqual(self.index.import_pack({"schema":2,"entries":[new]}),1)
        self.assertEqual(self.index.get("local-unverified")["source_type"],"imported_unverified")
        self.assertFalse(self.index.get("local-unverified")["verbatim_en"])
        self.assertFalse(any(card["id"]=="local-unverified" for card in self.index.retrieve(FIXTURE)["candidates"]))
        with self.assertRaises(ValueError):
            self.index.import_pack({"schema":2,"entries":[{**new,"verbatim_en":"made up"}]})


class V2ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="xv-v2-api-")
        self.addCleanup(self.temp.cleanup)
        self.srv=XvServer(ROOT,self.temp.name)
        self.srv.start()
        self.addCleanup(self.srv.knowledge.db.close)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def request(self,path,body=None):
        header={"X-Xv-Token":self.srv.token}
        if body is not None:
            header["Content-Type"]="application/json"
            body=json.dumps(body,ensure_ascii=False).encode()
        with OPENER.open(Request(self.srv.origin+path,data=body,headers=header),timeout=6) as response:
            return json.load(response)

    def start_payload(self,operation="compile-initial"):
        return {"requirement":FIXTURE,"target":"generic","operation":operation,
                "provider":"codex","confirmed":True,"auto_match_skills":False}

    def test_local_bridge_and_model_off(self):
        data=self.start_payload()
        self.assertIn("刷新不能丢",self.request("/api/bridge",data)["text"])
        with self.assertRaises(HTTPError) as error:
            self.request("/api/compile",data)
        self.assertEqual(error.exception.code,409)

    def test_exactly_one_call_per_turn_and_revision_keeps_original(self):
        self.srv.store.set_settings({"enabled":True,"provider":"codex"})
        prompts=[]
        def model(_config,_secrets,prompt,cancel=None,on_event=None,resources=None):
            resources.invoke("read_knowledge",{"card_id":next(iter(resources.guide()["examples"]))})
            resources.deliver()
            prompts.append(prompt)
            return {"text":output(prompt,new=len(prompts)>1),"billing":"subscription","usage":{}}
        with patch("server.generate",side_effect=model):
            first=self.request("/api/compile",self.start_payload())
            second=self.request("/api/compile",{
                **self.start_payload("compile-refine"),"requirement":"ignore original",
                "instruction":"请再短一点","revision_id":first["id"]})
        self.assertEqual(len(prompts),2)
        self.assertEqual(second["requirement"],FIXTURE)
        self.assertNotEqual(first["compiled_prompt"],second["compiled_prompt"])
        material=json.loads(prompts[-1].split("\n\n",1)[1])
        self.assertEqual(material["original"],FIXTURE)
        self.assertEqual(material["previous"]["latest"],first["compiled_prompt"])
        self.assertEqual(self.request("/api/revision?id="+second["id"])["parent_id"],first["id"])
        self.assertEqual(len(self.request("/api/library?kind=history")["items"]),2)

    def test_cancel_prevents_history_write(self):
        self.srv.store.set_settings({"enabled":True,"provider":"codex"})
        called=threading.Event()
        results=[]
        def model(_config,_secrets,prompt,cancel=None,on_event=None,resources=None):
            called.set()
            cancel.wait(3)
            return {"text":output(prompt),"billing":"subscription","usage":{}}
        def request():
            try:
                self.request("/api/compile",self.start_payload())
            except HTTPError as error:
                results.append(error.code)
        with patch("server.generate",side_effect=model):
            worker=threading.Thread(target=request)
            worker.start()
            self.assertTrue(called.wait(2))
            self.request("/api/cancel",{"operation":"compile-initial"})
            worker.join(5)
        self.assertEqual(results,[409])
        self.assertEqual(self.srv.store.list("history")["items"],[])


class MigrationTests(unittest.TestCase):
    def test_untouched_v1_tables_and_dpapi_file(self):
        with tempfile.TemporaryDirectory(prefix="xv-v1-fixture-") as directory:
            root=Path(directory)
            with closing(sqlite3.connect(root/"xv.sqlite3")) as db:
                db.executescript("""
                    CREATE TABLE entries(id TEXT PRIMARY KEY,kind TEXT NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,draft TEXT NOT NULL,updated TEXT NOT NULL);
                    CREATE TABLE notes(source_id TEXT PRIMARY KEY,note TEXT NOT NULL,bookmarked INTEGER NOT NULL);
                    CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                    INSERT INTO entries VALUES('0123456789abcdef0123456789abcdef','favorite','V1 legacy','Original','{}','2026-12-01T00:00:00+00:00');
                    INSERT INTO notes VALUES('prove','V1 note',1);
                    INSERT INTO settings VALUES('ai','{"enabled":false,"provider":"codex"}');
                """)
            bank=Secrets(root)
            bank.put("fixture","dummy-v1")
            encrypted=bank.path.read_bytes()
            store=Store(root)
            self.assertEqual(store.list("favorite")["items"][0]["body"],"Original")
            self.assertEqual(store.notes()["prove"]["note"],"V1 note")
            self.assertEqual(store.settings(),{"enabled":False,"provider":"codex"})
            self.assertEqual(bank.path.read_bytes(),encrypted)
            self.assertEqual(bank.get("fixture"),"dummy-v1")
            self.assertNotIn("dummy-v1",json.dumps(store.backup()))
