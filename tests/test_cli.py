import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "data"
        self.root.mkdir()
        self.manifest = self.base / "manifest.json"

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "backup_drift_check", *map(str, args)],
            cwd=PROJECT, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )

    def take_snapshot(self, *extra):
        result = self.cli("snapshot", self.root, "--output", self.manifest, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertEqual(result.stderr, "")
        return result

    def test_snapshot_and_clean_json_verification(self):
        (self.root / "empty").mkdir()
        (self.root / "hello.txt").write_text("hello", encoding="utf-8")
        self.take_snapshot()
        result = self.cli("verify", self.root, "--manifest", self.manifest, "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "schema_version": 1, "ok": True,
            "counts": {"baseline_entries": 2, "current_entries": 2}, "changes": [],
        })

    def test_json_drift_exit_status_and_order(self):
        (self.root / "z.txt").write_bytes(b"before")
        self.take_snapshot()
        (self.root / "z.txt").write_bytes(b"after!")
        (self.root / "a.txt").write_bytes(b"added")
        result = self.cli("verify", self.root, "--manifest", self.manifest, "--format", "json")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout)["changes"], [
            {"path": "a.txt", "code": "added"},
            {"path": "z.txt", "code": "content_changed"},
        ])

    def test_exclusion_policy_is_used_without_repeating_flag(self):
        (self.root / "cache").mkdir()
        (self.root / "cache" / "a").write_bytes(b"initial")
        self.take_snapshot("--exclude", "cache")
        (self.root / "cache" / "a").write_bytes(b"different")
        (self.root / "cache" / "b").write_bytes(b"new")
        result = self.cli("verify", self.root, "--manifest", self.manifest, "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])

    def test_existing_output_is_not_overwritten(self):
        self.manifest.write_bytes(b"keep these bytes")
        result = self.cli("snapshot", self.root, "--output", self.manifest)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr)
        self.assertEqual(self.manifest.read_bytes(), b"keep these bytes")

    def test_snapshot_output_inside_tree_is_rejected(self):
        output = self.root / "baseline.json"
        result = self.cli("snapshot", self.root, "--output", output)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr)
        self.assertFalse(output.exists())

    def test_invalid_manifest_and_missing_root_have_no_partial_stdout(self):
        self.manifest.write_text("{}", encoding="utf-8")
        bad_manifest = self.cli("verify", self.root, "--manifest", self.manifest, "--format", "json")
        self.assertEqual(bad_manifest.returncode, 2)
        self.assertEqual(bad_manifest.stdout, "")
        self.assertTrue(bad_manifest.stderr)
        self.manifest.unlink()
        self.take_snapshot()
        missing_root = self.cli("verify", self.base / "missing", "--manifest", self.manifest)
        self.assertEqual(missing_root.returncode, 2)
        self.assertEqual(missing_root.stdout, "")
        self.assertTrue(missing_root.stderr)

    def test_invalid_arguments_exit_two(self):
        for args in [(), ("verify",), ("snapshot", self.root), ("verify", self.root, "--manifest", self.manifest, "--format", "xml")]:
            result = self.cli(*args)
            with self.subTest(args=args):
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr)

    @unittest.skipIf(os.name == "nt", "Windows cannot create control-character filenames")
    def test_text_paths_escape_terminal_controls_and_json_recovers_names(self):
        self.take_snapshot()
        name = "line\n\x1b[31m.txt"
        (self.root / name).write_bytes(b"x")
        text_result = self.cli("verify", self.root, "--manifest", self.manifest)
        self.assertEqual(text_result.returncode, 1, text_result.stderr)
        self.assertNotIn("\x1b", text_result.stdout)
        self.assertNotIn(name, text_result.stdout)
        json_result = self.cli("verify", self.root, "--manifest", self.manifest, "--format", "json")
        self.assertEqual(json_result.returncode, 1, json_result.stderr)
        self.assertEqual(json.loads(json_result.stdout)["changes"][0]["path"], name)


if __name__ == "__main__":
    unittest.main()
