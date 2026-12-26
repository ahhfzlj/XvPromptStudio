"""Verify development-only test/proof dependencies are strictly excluded from EXE builds."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BuildIsolationTests(unittest.TestCase):
    def test_release_rejects_user_data_and_unknown_files(self):
        import tempfile
        from scripts.package_release import manifest
        for name in ("data", "_internal/.secrets.bin", "_internal/x.sqlite3-wal", "backup.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                entry = root / name
                entry.parent.mkdir(exist_ok=True)
                entry.mkdir() if name == "data" else entry.touch()
                with self.assertRaisesRegex(ValueError, "Unsafe|Unknown"):
                    manifest(root)

    def test_dev_requirements_file_declares_hypothesis_and_z3_only_in_dev(self):
        dev_path = ROOT / "requirements-dev.txt"
        self.assertTrue(dev_path.is_file(), "requirements-dev.txt must exist")
        dev_text = dev_path.read_text(encoding="utf-8").casefold()
        self.assertIn("hypothesis", dev_text)
        self.assertIn("z3-solver", dev_text)

        build_text = (ROOT / "requirements-build.txt").read_text(encoding="utf-8").casefold()
        self.assertNotIn("hypothesis", build_text)
        self.assertNotIn("z3", build_text)

    def test_build_script_excludes_dev_packages_and_checks_internal(self):
        script = (ROOT / "build/build_exe.ps1").read_text(encoding="utf-8")
        for mod in ("hypothesis", "z3"):
            self.assertIn(f"'--exclude-module','{mod}'", script)
        self.assertIn("_internal", script)
        self.assertIn("hypothesis|z3|libz3", script)


if __name__ == "__main__":
    unittest.main()
