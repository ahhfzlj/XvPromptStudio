import io
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from unittest import TestCase,skipUnless
from unittest.mock import patch,Mock
from semantic import SemanticIndex,shortlist,build_index,Encoder
from benchmark_semantic import rows
from optimizer_context import estimated_tokens,skill_catalog


class SearchTests(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.index=SemanticIndex(self.root/"bge-m3",self.root)
        self.store=Mock(semantic=self.index)

    def test_missing_and_corrupt(self):
        self.assertEqual(shortlist(self.store,rows,"测试","generic")[0],rows)
        self.assertEqual(self.index.state,"missing")
        self.index.folder.mkdir()
        (self.index.folder/"model_int8.onnx").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            Encoder(self.index.folder)
        with self.assertLogs(level="WARNING"), patch("urllib.request.urlopen",return_value=io.BytesIO(b"bad")):
            self.index._install(rows)
        self.assertEqual(self.index.state,"failed")
        self.assertEqual((self.index.folder/"model_int8.onnx").read_bytes(),b"bad")
        self.assertEqual(shortlist(self.store,rows,"测试","generic")[0],rows)

    def test_empty_preview_and_shutdown_never_start_model(self):
        engine=SemanticIndex(self.root,self.root)
        with patch("semantic.threading.Thread") as thread:
            self.assertEqual(engine.search(rows,"  ","generic"),[])
            self.assertEqual(engine.search([],"example","generic"),[])
            self.assertEqual(engine.state,"idle")
            engine.close()
            engine.refresh(rows)
            thread.assert_not_called()

    def test_query_error_clears_ready_state(self):
        engine=SemanticIndex(self.root,self.root)
        engine.state,engine.snapshot,engine.index="ready",rows,object()
        engine.encoder=Mock()
        engine.encoder.encode.side_effect=ValueError()
        with self.assertLogs(level="WARNING"):
            self.assertEqual(engine.search(rows,"example","generic"),[])
        self.assertEqual(engine.state,"failed")

    def test_cache_lifecycle(self):
        import numpy as np
        fake=Mock(key="A")
        fake.encode.return_value=np.ones(1024,dtype=np.float32)/32
        for n in (3,3,2):
            build_index(fake,self.index.path,rows[:n])
        self.assertEqual(fake.encode.call_count,3)
        with sqlite3.connect(self.index.path) as db:
            self.assertEqual(db.execute("select count(*) from embeddings").fetchone()[0],2)
        db.close()
        build_index(fake,self.index.path,[dict(rows[0],description="changed")])
        self.assertEqual(fake.encode.call_count,4)
        fake.key="B"
        build_index(fake,self.index.path,[dict(rows[0],description="changed")])
        self.assertEqual(fake.encode.call_count,5)

    @skipUnless(Path("models/bge-m3/model_int8.onnx").exists(),"Optional real weights")
    def test_real_filter_and_fallback(self):
        engine=SemanticIndex("models/bge-m3",self.root)
        self.addCleanup(engine.close)
        self.store.semantic=engine
        items=[dict(row,source="fixture",enabled=True,safety={"risk":"low"}) for row in rows]
        engine.refresh(items)
        start=time.monotonic()
        while engine.state=="building" and time.monotonic()-start<30:
            time.sleep(.05)
        self.assertEqual(engine.state,"ready")
        self.assertEqual(shortlist(self.store,items,"你好","generic")[0],items)
        self.assertEqual(shortlist(self.store,items,"测试"*400,"generic")[0],items)
        selected,report=shortlist(self.store,items,"程序打开特别慢","generic")
        self.assertEqual(len(selected),6)
        self.assertEqual(selected[0]["id"],"startup")
        self.assertLess(estimated_tokens(skill_catalog(selected)),.3*estimated_tokens(skill_catalog(items)))
        from compiler import compile_request
        self.store.list.return_value=items
        def check(prompt,resources):
            self.assertEqual(set(resources.items),{s["id"] for s in selected})
            self.assertIn("error",resources.invoke("read_skill",{"skill_id":"unknown"}))
            return '{"compiled_prompt":"ok"}'
        compile_request(None,check,"程序打开特别慢",skills=self.store)
        self.assertEqual(len(shortlist(self.store,items[:9],"程序打开特别慢","generic")[0]),9)
        start=time.monotonic()
        while engine.state=="building" and time.monotonic()-start<10:
            time.sleep(.05)
        self.assertEqual(engine.state,"ready")
        self.assertEqual(engine.snapshot,items[:9])
