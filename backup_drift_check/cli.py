"""Command line interface. Only snapshot writes a new manifest file."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from .core import DriftError, compare, load_manifest, snapshot


def _write_manifest(output: Path, manifest: dict) -> None:
    """Publish a fully written file without replacing any existing path."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(manifest, stream, ensure_ascii=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Save folder hashes and detect backup drift.")
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("snapshot", help="Write a new manifest outside the scanned folder")
    save.add_argument("root", type=Path)
    save.add_argument("--output", type=Path, required=True)
    save.add_argument("--exclude", action="append", default=[], metavar="BASENAME")
    verify = commands.add_parser("verify", help="Compare a folder with a saved manifest")
    verify.add_argument("root", type=Path)
    verify.add_argument("--manifest", type=Path, required=True)
    verify.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            root = args.root.resolve(strict=True)
            output = args.output.absolute()
            if output.resolve().is_relative_to(root):
                raise DriftError("Manifest output must be outside the scanned root")
            if os.path.lexists(output):
                raise DriftError("Manifest output already exists; choose a new filename")
            manifest = snapshot(root, args.exclude)
            _write_manifest(output, manifest)
            print(f"Saved manifest: {len(manifest['entries'])} entries")
            return 0
        baseline = load_manifest(args.manifest)
        report = compare(baseline, snapshot(args.root, baseline["excludes"]))
        if args.format == "json":
            print(json.dumps(report, ensure_ascii=True, indent=2))
        else:
            for change in report["changes"]:
                print(f"{change['code']}: {json.dumps(change['path'], ensure_ascii=True)}")
            print("OK: folder matches manifest" if report["ok"]
                  else f"DRIFT: {len(report['changes'])} changed entries")
        return 0 if report["ok"] else 1
    except (DriftError, OSError, UnicodeError, RecursionError) as exc:
        print("Error: " + ascii(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
