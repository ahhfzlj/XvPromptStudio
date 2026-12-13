"""Cache consistency, cross-connection invalidation, aliasing isolation, and Windows handle cleanup."""
import gc
from pathlib import Path
import shutil
import tempfile
import unittest

from db import Store
from optimizer_context import FlowReference
from retriever import Knowledge
from server import XvServer
from skills_store import SkillsStore
from visual_feedback import Preferences
import json

ROOT = Path(__file__).resolve().parents[1]
SEED = json.loads((ROOT / "assets/seed_kb.json").read_text(encoding="utf-8"))


class HotpathCacheTests(unittest.TestCase):
    def test_store_skills_and_preferences_release_handles_on_close_and_gc(self):
        td = tempfile.mkdtemp(prefix="xv-handle-")
        s = Store(td)
        sk = SkillsStore(ROOT, td)
        pf = Preferences(td)
        s.save({"kind": "favorite", "title": "t1", "body": "b1"})
        sk.list()
        pf.read()
        s.close()
        sk.close()
        pf.close()
        shutil.rmtree(td)
        self.assertFalse(Path(td).exists())

        # Also verify GC/finalizer fallback releases handles without explicit close().
        td2 = tempfile.mkdtemp(prefix="xv-handle-gc-")
        s2 = Store(td2)
        s2.save({"kind": "favorite", "title": "t2", "body": "b2"})
        del s2
        gc.collect()
        shutil.rmtree(td2)
        self.assertFalse(Path(td2).exists())

    def test_cross_connection_write_invalidates_store_and_skills_cache(self):
        with tempfile.TemporaryDirectory(prefix="xv-xconn-") as td:
            sa = Store(td)
            sb = Store(td)
            self.addCleanup(sa.close)
            self.addCleanup(sb.close)
            self.assertEqual(sa.list("favorite")["items"], [])
            # External connection writes a new entry.
            sb.save({"kind": "favorite", "title": "跨连接新条目", "body": "内容"})
            items = sa.list("favorite")["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "跨连接新条目")

            # Same check for settings_profiles and notes.
            sb.set_settings({"provider": "deepseek", "enabled": True, "model": "deepseek-chat"})
            self.assertEqual(sa.settings_profiles()["active_provider"], "deepseek")
            sb.set_note("teach", "跨连接笔记", True)
            self.assertEqual(sa.notes()["teach"]["note"], "跨连接笔记")

            # Same check for SkillsStore across two instances.
            ska = SkillsStore(ROOT, td)
            skb = SkillsStore(ROOT, td)
            self.addCleanup(ska.close)
            self.addCleanup(skb.close)
            self.assertTrue(ska.item("image-prompting")["enabled"])
            skb.enable("image-prompting", False, False)
            self.assertFalse(ska.item("image-prompting")["enabled"])

    def test_returned_objects_do_not_alias_internal_cache(self):
        with tempfile.TemporaryDirectory(prefix="xv-alias-") as td:
            store = Store(td)
            self.addCleanup(store.close)
            store.save({"kind": "favorite", "title": "原标题", "body": "原正文", "draft": {"target": "generic"}})
            res1 = store.list("favorite")
            res1["items"][0]["title"] = "被篡改"
            res1["items"][0]["draft"]["target"] = "corrupted"
            res1["items"].clear()
            res2 = store.list("favorite")
            self.assertEqual(len(res2["items"]), 1)
            self.assertEqual(res2["items"][0]["title"], "原标题")
            self.assertEqual(res2["items"][0]["draft"]["target"], "generic")

            skills = SkillsStore(ROOT, td)
            self.addCleanup(skills.close)
            sl1 = skills.list()
            sl1[0]["name"] = "mutated"
            sl1[0]["references"].append("evil")
            sl1.clear()
            sl2 = skills.list()
            self.assertGreaterEqual(len(sl2), 3)
            self.assertNotEqual(sl2[0]["name"], "mutated")
            self.assertNotIn("evil", sl2[0]["references"])

            kb = Knowledge(SEED, td)
            self.addCleanup(kb.db.close)
            r1 = kb.retrieve("记账工具刷新不丢")
            r1["candidates"].clear()
            r2 = kb.retrieve("记账工具刷新不丢")
            self.assertGreaterEqual(len(r2["candidates"]), 8)

            flow = FlowReference(ROOT, td)
            f1 = flow.read()
            f1["practices"].append("mutated")
            f2 = flow.read()
            self.assertNotIn("mutated", f2["practices"])

    def test_xvserver_server_close_releases_all_db_handles(self):
        td = tempfile.mkdtemp(prefix="xv-srv-close-")
        app = XvServer(ROOT, td)
        app.start()
        app.store.list()
        app.skills.list()
        app.preferences.read()
        app.shutdown()
        app.server_close()
        shutil.rmtree(td)
        self.assertFalse(Path(td).exists())

    def test_wal_mode_external_write_bypasses_cache(self):
        import sqlite3
        with tempfile.TemporaryDirectory(prefix="xv-wal-") as td:
            sa = Store(td)
            sb = Store(td)
            # Switch DB to persistent WAL mode externally.
            con = sqlite3.connect(sa.path)
            con.execute("PRAGMA journal_mode=WAL")
            con.close()
            self.assertEqual(sa.list("favorite")["items"], [])
            sb.save({"kind": "favorite", "title": "WAL写入", "body": "内容"})
            items = sa.list("favorite")["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["title"], "WAL写入")

    def test_version_none_bypasses_and_clears_cache(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(prefix="xv-ver-none-") as td:
            sa = Store(td)
            sb = Store(td)
            sa.save({"kind": "favorite", "title": "初始", "body": "a"})
            with patch.object(sa._db, "version", return_value=None):
                self.assertEqual(len(sa.list("favorite")["items"]), 1)
                sb.save({"kind": "favorite", "title": "新增", "body": "b"})
                self.assertEqual(len(sa.list("favorite")["items"]), 2)

            ska = SkillsStore(ROOT, td)
            skb = SkillsStore(ROOT, td)
            with patch.object(ska._db, "version", return_value=None):
                self.assertTrue(ska.item("image-prompting")["enabled"])
                skb.enable("image-prompting", False, False)
                self.assertFalse(ska.item("image-prompting")["enabled"])

            pfa = Preferences(td)
            pfb = Preferences(td)
            with patch.object(pfa._db, "version", return_value=None):
                self.assertTrue(pfa.read()["enabled"])
                pfb.change({"action": "master", "enabled": False, "confirmed": True})
                self.assertFalse(pfa.read()["enabled"])

    def test_fts_cache_respects_all_fields_and_unhashable_previous(self):
        with tempfile.TemporaryDirectory(prefix="xv-fts-key-") as td1, \
                tempfile.TemporaryDirectory(prefix="xv-fts-key2-") as td2:
            base = dict(SEED["entries"][0])
            s1 = {"entries": [{**base, "id": "custom-fts-card", "sha256": "", "keywords": "alphaunique", "zh_summary": "alphaunique"}]}
            s2 = {"entries": [{**base, "id": "custom-fts-card", "sha256": "", "keywords": "betaunique", "zh_summary": "betaunique"}]}
            kb1 = Knowledge(s1, td1)
            self.addCleanup(kb1.db.close)
            self.assertTrue(any(h["card_id"] == "custom-fts-card" for h in kb1.search("alphaunique")))
            kb2 = Knowledge(s2, td2)
            self.addCleanup(kb2.db.close)
            self.assertTrue(any(h["card_id"] == "custom-fts-card" for h in kb2.search("betaunique")))
            self.assertFalse(any(h["card_id"] == "custom-fts-card" for h in kb2.search("alphaunique")))

            # Unhashable items inside previous must not raise TypeError.
            out = kb1.retrieve("记账工具", previous=[{"bad": 1}, "custom-fts-card", {"more": 2}])
            self.assertIn("candidates", out)


if __name__ == "__main__":
    unittest.main()
