"""Offline discovery/import regression: GitHub core quota and builtin catalog."""
from io import BytesIO
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

import github_catalog as gh
from skills_store import SkillsStore

ROOT = Path(__file__).resolve().parents[1]
SKILL = "skills/example/SKILL.md"
DOC = b"---\nname: quota-example\ndescription: Fixture skill\nlicense: MIT\n---\n\nOffline test."
SHA = "a" * 40


class Discovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = SkillsStore(ROOT, tmp.name)
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("Network disabled")))
        self.opener = self.enterContext(patch.object(gh, "build_opener")).return_value
        self.enterContext(patch.object(gh, "_core_until", 0))
        self.enterContext(patch.dict(gh._pending, clear=True))
        self.urls = []

    def simulate(self, code, headers, comment=SHA):
        def respond(request, **kwargs):
            url = request.full_url
            self.urls.append(url)
            if url.startswith("https://api.github.com/"):
                raise HTTPError(url, code, "Fixture", headers, BytesIO(b"{}"))
            self.assertTrue(url.startswith("https://codeload.github.com/"), url)
            archive = BytesIO()
            with ZipFile(archive, "w") as z:
                z.comment = comment.encode()
                z.writestr("repo-main/" + SKILL, DOC)
                z.writestr("repo-main/other/SKILL.md", DOC)
            archive.seek(0)
            return archive
        self.opener.open.side_effect = respond

    def quota(self, comment=SHA):
        self.simulate(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Resource": "core",
                            "X-RateLimit-Reset": str(int(time.time()) + 600)}, comment)

    def test_discover_preview_confirm(self):
        self.quota()
        found = gh.choices("fixtures/limited", "main", "skills")
        self.assertEqual(found["paths"], [SKILL])
        review = self.store.preview_import(dict(repo=found["repo"], ref=found["ref"], path=SKILL))
        self.assertNotIn("quota-example", {s["id"] for s in self.store.list()})
        item = self.store.confirm(review["review_id"])
        self.assertEqual(self.store.body(item).strip(), "Offline test.")
        self.assertEqual(item["commit"], SHA)
        self.assertEqual(self.urls.count("https://codeload.github.com/fixtures/limited/zip/refs/heads/main"), 1)

        self.store.enable(item["id"], False, False)
        update = self.store.preview_import({"id": item["id"]})
        self.assertTrue(update["unchanged"])
        self.assertFalse(self.store.item(item["id"])["enabled"])
        self.assertEqual(self.urls.count("https://codeload.github.com/fixtures/limited/zip/refs/heads/main"), 2)

    def test_pinned_commit_must_match(self):
        self.quota()
        self.assertEqual(gh.choices("fixtures/pinned", SHA, "skills")["paths"], [SKILL])
        self.assertIn("https://codeload.github.com/fixtures/pinned/zip/" + SHA, self.urls)
        with self.assertRaises(ValueError):
            gh.choices("fixtures/pinned", "b" * 40, "skills")

    def test_default_branch(self):
        self.quota()
        found = gh.choices("fixtures/default", None, "")
        self.assertEqual(found["paths"], ["other/SKILL.md", SKILL])
        self.assertIn("https://codeload.github.com/fixtures/default/zip/HEAD", self.urls)

    def test_deny_and_retry_after_do_not_download(self):
        for code, headers in [(403, {}), (429, {"Retry-After": "120"})]:
            with self.subTest(code=code):
                self.simulate(code, headers)
                with self.assertRaises(ValueError):
                    gh.choices("fixtures/blocked" + str(code), "main", "")
                self.assertTrue(self.urls)
                self.assertTrue(all(u.startswith("https://api.github.com/") for u in self.urls))
                self.urls.clear()

    def test_archive_without_commit_is_not_installed(self):
        self.quota(comment="")
        with self.assertRaises(ValueError):
            self.store.preview_import(dict(repo="fixtures/nocommit", ref="main", path=SKILL))
        self.assertTrue(any("codeload.github.com" in url for url in self.urls))
        self.assertNotIn("quota-example", {s["id"] for s in self.store.list()})

    def test_retired_builtin_absent_even_with_saved_toggle(self):
        with self.store.connection() as db, db:
            db.execute("INSERT INTO skills(id,enabled) VALUES (?,1)", ("anime-aesthetics",))
        ids = {s["id"] for s in self.store.list()}
        self.assertNotIn("anime-aesthetics", ids)
        self.assertTrue({"google-flow-image", "image-prompting", "wallpaper-composition"} <= ids)

