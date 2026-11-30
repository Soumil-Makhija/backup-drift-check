"""Dependency-free manifest validation, streaming snapshots and comparison."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Iterable


class DriftError(ValueError):
    """An invalid manifest or an incomplete scan; never a clean result."""


def _basenames(excludes: Iterable[str]) -> list[str]:
    if isinstance(excludes, (str, bytes)):
        raise DriftError("Exclusions must be a collection of basenames")
    names = list(excludes)
    for name in names:
        if (not isinstance(name, str) or not name or name in {".", ".."}
                or any(c in name for c in "/\\\0")):
            raise DriftError("Exclusions must be nonempty basenames without separators")
    return sorted(set(names))


def _path(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise DriftError("Entry paths must be nonempty relative POSIX paths")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise DriftError("Entry paths cannot contain empty, dot or dot-dot components")
    return value


def validate_manifest(value: object) -> dict:
    """Return a canonical copy; never interpret manifest paths as disk paths."""
    fields = {"schema_version", "algorithm", "excludes", "entries"}
    if not isinstance(value, dict) or set(value) != fields:
        raise DriftError("Manifest must contain exactly schema_version, algorithm, excludes, entries")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise DriftError("Unsupported manifest schema_version")
    if value["algorithm"] != "sha256":
        raise DriftError("Unsupported manifest algorithm")
    if not isinstance(value["excludes"], list) or not isinstance(value["entries"], list):
        raise DriftError("Manifest excludes and entries must be arrays")
    excludes = _basenames(value["excludes"])
    if len(excludes) != len(value["excludes"]):
        raise DriftError("Duplicate exclusions")
    entries: dict[str, dict] = {}
    for entry in value["entries"]:
        if not isinstance(entry, dict):
            raise DriftError("Each manifest entry must be an object")
        path = _path(entry.get("path"))
        if path in entries:
            raise DriftError("Duplicate entry path: " + ascii(path))
        if any(part in excludes for part in path.split("/")):
            raise DriftError("Manifest contains an excluded entry: " + ascii(path))
        kind = entry.get("kind")
        if kind == "directory":
            if set(entry) != {"path", "kind"}:
                raise DriftError("Directory entry has unexpected fields")
        elif kind == "file":
            if set(entry) != {"path", "kind", "size", "sha256"}:
                raise DriftError("File entry fields must be path, kind, size, sha256")
            if type(entry["size"]) is not int or entry["size"] < 0:
                raise DriftError("File size must be a nonnegative integer")
            if not isinstance(entry["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
                raise DriftError("File sha256 must contain 64 lowercase hexadecimal digits")
        else:
            raise DriftError("Entry kind must be file or directory")
        entries[path] = dict(entry)
    for path in entries:
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = entries.get("/".join(parts[:i]))
            if parent is None or parent["kind"] != "directory":
                raise DriftError("Missing directory parent for " + ascii(path))
    return {"schema_version": 1, "algorithm": "sha256", "excludes": excludes,
            "entries": [entries[p] for p in sorted(entries)]}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise DriftError("Duplicate JSON object key: " + ascii(key))
        result[key] = value
    return result


def load_manifest(path: str | Path) -> dict:
    try:
        with Path(path).open(encoding="utf-8") as stream:
            value = json.load(stream, object_pairs_hook=_unique_object)
        return validate_manifest(value)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise DriftError("Cannot read manifest: " + ascii(str(exc))) from exc


def _signature(info: os.stat_result, *, include_ctime: bool = True) -> tuple:
    fields = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)
    return fields + (info.st_ctime_ns,) if include_ctime else fields


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _hash_file(path: Path, expected: os.stat_result) -> dict:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    # The tree must be trusted and stable. NOFOLLOW additionally closes the final
    # symlink race on platforms that provide it; this is not a traversal sandbox.
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        # On Windows, stat() and fstat() can disagree on whether ctime means
        # creation or metadata-change time. Compare ctime only within one API.
        if (not stat.S_ISREG(before.st_mode)
                or _signature(before, include_ctime=False)
                != _signature(expected, include_ctime=False)):
            raise DriftError("Entry changed while scanning: " + ascii(str(path)))
        digest = hashlib.sha256()
        total = 0
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            total += len(chunk)
        if total != before.st_size or _signature(os.fstat(stream.fileno())) != _signature(before):
            raise DriftError("File changed while hashing: " + ascii(str(path)))
    if _signature(path.stat(follow_symlinks=False)) != _signature(expected):
        raise DriftError("Entry changed after hashing: " + ascii(str(path)))
    return {"kind": "file", "size": total, "sha256": digest.hexdigest()}


def snapshot(root: str | Path, excludes: Iterable[str] = ()) -> dict:
    """Hash regular files and record directories; reject links/special entries."""
    skipped = _basenames(excludes)
    entries: list[dict] = []
    try:
        base = Path(root).resolve(strict=True)
        if not base.is_dir():
            raise DriftError("Snapshot root must be a directory")
        stack = [base]
        while stack:
            directory = stack.pop()
            before = directory.stat(follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode) or _reparse(before):
                raise DriftError("Directory changed or is a reparse point: " + ascii(str(directory)))
            with os.scandir(directory) as children:
                for child in children:
                    if child.name in skipped:
                        continue
                    path = Path(child.path)
                    relative = path.relative_to(base).as_posix()
                    _path(relative)
                    # Windows DirEntry.stat() omits inode/device identity. A
                    # fresh path stat is comparable with the opened file's
                    # fstat, and avoids relying on cached directory metadata.
                    info = path.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode) or _reparse(info):
                        raise DriftError("Links/reparse points are unsupported: " + ascii(relative))
                    if stat.S_ISDIR(info.st_mode):
                        entries.append({"path": relative, "kind": "directory"})
                        stack.append(path)
                    elif stat.S_ISREG(info.st_mode):
                        entries.append({"path": relative, **_hash_file(path, info)})
                    else:
                        raise DriftError("Special files are unsupported: " + ascii(relative))
            if _signature(directory.stat(follow_symlinks=False)) != _signature(before):
                raise DriftError("Directory changed while scanning: " + ascii(str(directory)))
    except (OSError, RuntimeError) as exc:
        raise DriftError("Cannot scan folder: " + ascii(str(exc))) from exc
    return validate_manifest({"schema_version": 1, "algorithm": "sha256",
                              "excludes": skipped, "entries": entries})


def compare(baseline: object, current: object) -> dict:
    """Classify entry differences, independent of filesystem state."""
    old = validate_manifest(baseline)
    new = validate_manifest(current)
    if old["excludes"] != new["excludes"]:
        raise DriftError("Cannot compare manifests with different exclusions")
    left = {e["path"]: e for e in old["entries"]}
    right = {e["path"]: e for e in new["entries"]}
    changes = []
    for path in sorted(left.keys() | right.keys()):
        if path not in left:
            code = "added"
        elif path not in right:
            code = "missing"
        elif left[path]["kind"] != right[path]["kind"]:
            code = "type_changed"
        elif left[path] != right[path]:
            code = "content_changed"
        else:
            continue
        changes.append({"path": path, "code": code})
    return {"schema_version": 1, "ok": not changes,
            "counts": {"baseline_entries": len(left), "current_entries": len(right)},
            "changes": changes}
