import copy
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backup_drift_check.core import (
    DriftError,
    compare,
    load_manifest,
    snapshot,
    validate_manifest,
)


def manifest(entries=(), excludes=()):
    return {
        "schema_version": 1,
        "algorithm": "sha256",
        "excludes": list(excludes),
        "entries": list(entries),
    }


def file_entry(path, data=b"hello"):
    return {
        "path": path,
        "kind": "file",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def directory_entry(path):
    return {"path": path, "kind": "directory"}


class StatWithCTime:
    def __init__(self, original, offset):
        self.original = original
        self.st_ctime_ns = original.st_ctime_ns + offset

    def __getattr__(self, name):
        return getattr(self.original, name)


class TreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "tree"
        self.root.mkdir()

    def test_empty_tree_has_no_entries(self):
        self.assertEqual(snapshot(self.root), manifest())

    def test_nested_files_empty_directories_and_binary_hash(self):
        (self.root / "empty").mkdir()
        (self.root / "nested").mkdir()
        payload = b"\x00\xff\n" * 500000
        (self.root / "nested" / "data.bin").write_bytes(payload)
        (self.root / "a.txt").write_bytes(b"hello")
        expected = manifest([
            file_entry("a.txt"),
            directory_entry("empty"),
            directory_entry("nested"),
            file_entry("nested/data.bin", payload),
        ])
        self.assertEqual(snapshot(self.root), expected)
        self.assertEqual(snapshot(self.root), expected)

    def test_hidden_entries_are_included_without_default_exclusions(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "HEAD").write_bytes(b"ref")
        (self.root / ".hidden").write_bytes(b"")
        self.assertEqual(
            [e["path"] for e in snapshot(self.root)["entries"]],
            [".git", ".git/HEAD", ".hidden"],
        )

    def test_hashes_files_when_directory_listing_has_reduced_identity_metadata(self):
        # Windows DirEntry.stat can omit identity fields that os.stat/fstat
        # populate. A healthy file must not be mistaken for a replaced file.
        (self.root / "data.txt").write_bytes(b"hello")
        real_scandir = os.scandir

        class ReducedStat:
            st_ino = st_dev = st_nlink = 0

            def __init__(self, original):
                self.original = original

            def __getattr__(self, name):
                return getattr(self.original, name)

        class ReducedEntry:
            def __init__(self, original):
                self.original = original
                self.name = original.name
                self.path = original.path

            def stat(self, **kwargs):
                return ReducedStat(self.original.stat(**kwargs))

        @contextmanager
        def reduced_scandir(path):
            with real_scandir(path) as children:
                yield (ReducedEntry(child) for child in children)

        with patch("backup_drift_check.core.os.scandir", reduced_scandir):
            self.assertEqual(snapshot(self.root), manifest([file_entry("data.txt")]))

    def test_path_and_descriptor_ctime_semantics_can_differ(self):
        # CPython on Windows can return birthtime from path stat and change
        # time from fstat. Stable descriptor metadata still permits hashing.
        (self.root / "data.txt").write_bytes(b"hello")
        real_fstat = os.fstat

        def descriptor_stat(fd):
            return StatWithCTime(real_fstat(fd), 1000000000)

        with patch("backup_drift_check.core.os.fstat", descriptor_stat):
            self.assertEqual(snapshot(self.root), manifest([file_entry("data.txt")]))

    def test_descriptor_ctime_change_during_hash_is_still_rejected(self):
        (self.root / "data.txt").write_bytes(b"hello")
        real_fstat = os.fstat
        observations = 0

        def changing_descriptor_stat(fd):
            nonlocal observations
            observations += 1
            return StatWithCTime(real_fstat(fd), observations * 1000000000)

        with patch("backup_drift_check.core.os.fstat", changing_descriptor_stat):
            with self.assertRaises(DriftError):
                snapshot(self.root)

    def test_same_size_edit_with_preserved_timestamp_is_content_change(self):
        target = self.root / "document.txt"
        target.write_bytes(b"good")
        before = snapshot(self.root)
        st = target.stat()
        target.write_bytes(b"evil")
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
        report = compare(before, snapshot(self.root))
        self.assertFalse(report["ok"])
        self.assertEqual(report["changes"], [
            {"path": "document.txt", "code": "content_changed"},
        ])

    def test_added_missing_and_type_changed_entries(self):
        (self.root / "missing").mkdir()
        (self.root / "type").write_bytes(b"")
        before = snapshot(self.root)
        (self.root / "missing").rmdir()
        (self.root / "type").unlink()
        (self.root / "type").mkdir()
        (self.root / "added").write_bytes(b"new")
        self.assertEqual(compare(before, snapshot(self.root)), {
            "schema_version": 1,
            "ok": False,
            "counts": {"baseline_entries": 2, "current_entries": 2},
            "changes": [
                {"path": "added", "code": "added"},
                {"path": "missing", "code": "missing"},
                {"path": "type", "code": "type_changed"},
            ],
        })

    def test_equal_content_ignores_timestamps(self):
        path = self.root / "a"
        path.write_bytes(b"hello")
        before = snapshot(self.root)
        os.utime(path, (1000000000, 1000000000))
        report = compare(before, snapshot(self.root))
        self.assertTrue(report["ok"])
        self.assertEqual(report["changes"], [])

    def test_exclusions_match_exact_basename_at_every_depth(self):
        (self.root / "cache").mkdir()
        (self.root / "cache" / "hidden.txt").write_bytes(b"ignore")
        (self.root / "nested").mkdir()
        (self.root / "nested" / "cache").write_bytes(b"ignore")
        (self.root / "cache.txt").write_bytes(b"keep")
        result = snapshot(self.root, excludes=["cache", "unused", "cache"])
        self.assertEqual(result["excludes"], ["cache", "unused"])
        self.assertEqual([e["path"] for e in result["entries"]], ["cache.txt", "nested"])

    def test_missing_root_and_file_root_are_errors(self):
        target = self.base / "file"
        target.write_bytes(b"x")
        for root in [self.base / "absent", target]:
            with self.subTest(root=root), self.assertRaises(DriftError):
                snapshot(root)

    def test_symlinks_are_rejected_including_dangling_links(self):
        for name, target in [("link", self.root), ("dangling", self.base / "absent")]:
            path = self.root / name
            try:
                path.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            with self.subTest(name=name), self.assertRaises(DriftError):
                snapshot(self.root)
            path.unlink()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs unavailable")
    def test_fifo_is_rejected_without_reading(self):
        os.mkfifo(self.root / "pipe")
        with self.assertRaises(DriftError):
            snapshot(self.root)

    @unittest.skipIf(os.name == "nt", "Windows cannot create backslash names")
    def test_backslash_name_rejected(self):
        (self.root / "bad\\name").write_bytes(b"x")
        with self.assertRaises(DriftError):
            snapshot(self.root)


class ManifestTests(unittest.TestCase):
    def test_valid_unsorted_manifest_is_canonicalized_without_mutating_input(self):
        original = manifest([file_entry("z"), directory_entry("a"), file_entry("a/b")], ["unused-z", "unused-a"])
        saved = copy.deepcopy(original)
        result = validate_manifest(original)
        self.assertEqual([e["path"] for e in result["entries"]], ["a", "a/b", "z"])
        self.assertEqual(result["excludes"], ["unused-a", "unused-z"])
        self.assertEqual(original, saved)

    def test_reject_invalid_top_level_fields(self):
        cases = [None, [], {}, {**manifest(), "schema_version": True},
                 {**manifest(), "schema_version": 2},
                 {**manifest(), "algorithm": "md5"},
                 {**manifest(), "extra": "unexpected"},
                 {**manifest(), "entries": {}},
                 {**manifest(), "excludes": "cache"}]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(DriftError):
                validate_manifest(value)

    def test_reject_invalid_file_and_directory_metadata(self):
        good = file_entry("a")
        cases = [
            {**good, "size": -1}, {**good, "size": True},
            {**good, "size": 1.5}, {**good, "size": "5"},
            {**good, "sha256": "a" * 63}, {**good, "sha256": "G" * 64},
            {**good, "sha256": good["sha256"].upper()},
            {**good, "kind": "link"}, {**good, "extra": 1},
            {"path": "a", "kind": "file", "size": 0},
            {"path": "a", "kind": "directory", "size": 0},
            "a", None,
        ]
        for entry in cases:
            with self.subTest(entry=entry), self.assertRaises(DriftError):
                validate_manifest(manifest([entry]))

    def test_reject_invalid_paths(self):
        for path in ["", "/absolute", ".", "..", "a/../b", "a/./b", "a//b", "a/", "a\\b", 5, None]:
            with self.subTest(path=path), self.assertRaises(DriftError):
                validate_manifest(manifest([directory_entry(path)]))

    def test_reject_duplicate_paths_missing_parents_and_file_parents(self):
        for entries in [
            [file_entry("a"), file_entry("a")],
            [file_entry("a/b")],
            [file_entry("a"), file_entry("a/b")],
            [directory_entry("a"), file_entry("a/b/c")],
        ]:
            with self.subTest(entries=entries), self.assertRaises(DriftError):
                validate_manifest(manifest(entries))

    def test_reject_invalid_exclusion_names(self):
        for name in ["", ".", "..", "a/b", "a\\b", 2, None]:
            with self.subTest(name=name), self.assertRaises(DriftError):
                validate_manifest(manifest(excludes=[name]))

    def test_compare_rejects_different_exclusion_policy(self):
        with self.assertRaises(DriftError):
            compare(manifest(), manifest(excludes=["cache"]))

    def test_compare_validates_both_inputs(self):
        for baseline, current in [(manifest(), {}), ({}, manifest())]:
            with self.subTest(baseline=baseline), self.assertRaises(DriftError):
                compare(baseline, current)

    def test_load_manifest_rejects_duplicate_keys_and_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            fixtures = [
                b'{"schema_version":1,"schema_version":1,"algorithm":"sha256","excludes":[],"entries":[]}',
                b'{"schema_version":1,"algorithm":"sha256","excludes":[],"entries":[{"path":"a","path":"b","kind":"directory"}]}',
                b"{invalid}", b"\xff", b"[]",
            ]
            for contents in fixtures:
                path.write_bytes(contents)
                with self.subTest(contents=contents), self.assertRaises(DriftError):
                    load_manifest(path)

    def test_load_valid_manifest_and_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            expected = manifest([file_entry("a")])
            path.write_text(json.dumps(expected), encoding="utf-8")
            self.assertEqual(load_manifest(path), expected)
            with self.assertRaises(DriftError):
                load_manifest(Path(tmp) / "missing.json")


if __name__ == "__main__":
    unittest.main()
