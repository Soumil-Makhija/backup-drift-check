"""Run the installed package against synthetic source and backup folders."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def run(*args: str, expected: int) -> subprocess.CompletedProcess:
    result = subprocess.run([sys.executable, "-m", "backup_drift_check", *args],
                            text=True, capture_output=True)
    if result.returncode != expected:
        raise RuntimeError(f"Expected exit {expected}, got {result.returncode}: {result.stderr}")
    return result


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="backup-drift-demo-") as temporary:
        base = Path(temporary)
        source = base / "source"
        source.mkdir()
        (source / "docs").mkdir()
        (source / "notes.txt").write_bytes(b"good")
        (source / "old.txt").write_bytes(b"keep")
        backup = base / "backup"
        shutil.copytree(source, backup)
        manifest = base / "baseline.json"
        run("snapshot", str(source), "--output", str(manifest), expected=0)
        clean = run("verify", str(backup), "--manifest", str(manifest), "--format", "json", expected=0)
        assert json.loads(clean.stdout)["ok"] is True
        (backup / "notes.txt").write_bytes(b"evil")
        (backup / "old.txt").unlink()
        (backup / "empty").mkdir()
        drift = run("verify", str(backup), "--manifest", str(manifest), "--format", "json", expected=1)
        report = json.loads(drift.stdout)
        assert report["changes"] == [
            {"path": "empty", "code": "added"},
            {"path": "notes.txt", "code": "content_changed"},
            {"path": "old.txt", "code": "missing"},
        ]
        print(drift.stdout, end="")


if __name__ == "__main__":
    main()
