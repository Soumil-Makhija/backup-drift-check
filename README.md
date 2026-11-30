# Backup Drift Check

Save a folder's SHA-256 manifest, then compare a backup or a later copy against
it. Detect added, missing, content-changed and type-changed entries, including
empty directories. Python 3.11+, no runtime dependencies, no network calls.

```sh
python -m pip install .
backup-drift-check snapshot ./source --output ./source-manifest.json
backup-drift-check verify ./backup --manifest ./source-manifest.json
backup-drift-check verify ./backup --manifest ./source-manifest.json --format json
```

The output manifest must be **outside** the scanned folder and must not already
exist. Choose a new filename for each snapshot. Parent directories must already
exist. Creating a manifest uses a temporary file and an exclusive hard link in
the destination directory; filesystems without hard-link support return an
error. Snapshotting never overwrites an existing manifest. Verification reads
only and never changes the folder or manifest.

Without installation, use `python -m backup_drift_check` from this checkout.

## Try it

This example uses synthetic files in a new temporary directory:

```sh
python scripts/demo.py
```

The demo makes a snapshot, checks an identical backup, then changes four bytes
to four different bytes, removes a file and adds an empty directory. It asserts
that the clean control exits 0 and the drift report exits 1, then prints:

```json
{
  "schema_version": 1,
  "ok": false,
  "counts": {
    "baseline_entries": 3,
    "current_entries": 3
  },
  "changes": [
    {"path": "empty", "code": "added"},
    {"path": "notes.txt", "code": "content_changed"},
    {"path": "old.txt", "code": "missing"}
  ]
}
```

Exit codes: **0** snapshot saved or folder matches, **1** drift detected,
**2** invalid usage, manifest or scan/write failure. Errors go to stderr with
no result on stdout. Text reports JSON-quote filenames; text and JSON escape
non-ASCII and control characters so filenames cannot inject terminal commands.

## Comparison rules

| Code | Meaning |
| --- | --- |
| `added` | Path exists only in the checked folder. |
| `missing` | Path exists only in the saved manifest. |
| `type_changed` | The same path changed between file and directory. |
| `content_changed` | A file's byte count or SHA-256 digest changed. |

A file replaced by a directory can also produce added descendant entries.
Moves appear as missing plus added paths; rename detection is outside v0.1.
Timestamps, permissions, ownership and extended attributes are not compared.
Paths are relative, case-sensitive POSIX strings and results are sorted by
Unicode code point. There is no case folding or Unicode normalization. All
regular files and directories, including hidden entries and `.git`, are included
unless explicitly excluded. Backslash-containing names are rejected to keep the
manifest path format unambiguous across platforms.

Exclude exact basenames at every depth with repeated options:

```sh
backup-drift-check snapshot ./source --output ./manifest.json \
  --exclude .git --exclude node_modules --exclude .DS_Store
```

Exclusions are case-sensitive literal names, not globs. They are saved in the
manifest; `verify` always uses that same policy. Excluded directory contents are
never visited. An excluded link is therefore ignored too. Exclusions deliberately
reduce coverage; inspect them when reviewing a manifest.

## Manifest and Python API

```python
from pathlib import Path
from backup_drift_check import compare, snapshot

baseline = snapshot(Path("source"), excludes=[".git"])
current = snapshot(Path("backup"), excludes=baseline["excludes"])
report = compare(baseline, current)
print(report["ok"], report["changes"])
```

Manifests contain `schema_version: 1`, `algorithm: "sha256"`, `excludes`, and
`entries`. Directory entries contain `path` and `kind: "directory"`; file entries
also contain `kind: "file"`, `size`, and `sha256`. An empty root has zero entries.
The root name is not recorded, allowing comparisons between different folders.
Content is streamed in 1 MiB chunks; the manifest and directory listing metadata
use memory proportional to the number of entries. Files are read fully, even when
their timestamps match.

`validate_manifest()` returns a validated canonical copy. It rejects unexpected
fields, duplicate paths, missing directory parents, invalid paths, unsupported
versions/algorithms, malformed digests, invalid sizes and excluded entries.
`load_manifest()` additionally rejects duplicate JSON object keys and invalid
UTF-8/JSON. `compare()` validates both manifests and rejects different exclusion
policies. Invalid inputs raise `DriftError` rather than return an empty report.
Manifest paths are compared as strings; they are never opened on disk.

## Boundaries

Use trusted, stable folders. Symlinks, Windows reparse points and special files
are rejected instead of followed. An explicitly supplied root path is resolved
first, so a root symlink selects its target. Ordinary hard-linked files are
hashed separately; their link relationship is not recorded. Basic metadata
checks detect some changes while reading, but a scan is **not an atomic
filesystem snapshot** and is not a sandbox against concurrent path replacement.
Stop writers or snapshot the filesystem separately when consistency matters.

A matching report establishes equality with the supplied hashes and policy at
scan time. It does not authenticate the manifest, prove backup provenance,
test restore software, or restore files. Keep the baseline separately protected;
someone who can edit both data and manifest can replace the hashes too. No
encryption, signatures, incremental hash cache, repair or deletion is included.

## Development

```sh
python -m unittest discover -v
python scripts/demo.py
python -m pip install .
python -m pip check
```

`core.py` handles strict manifest validation, streaming scans and pure comparison;
`cli.py` handles arguments, reports and exclusive manifest publication. Tests
cover content drift, empty directories, type changes, exclusions, invalid input,
links, errors and subprocess exit codes. GitHub Actions runs the tests, package
installation and demo on Ubuntu and Windows with Python 3.11 and 3.14.

MIT license. Optional next increments: offline comparison of two saved manifests
and signed-manifest integration with an explicitly chosen trust model.
