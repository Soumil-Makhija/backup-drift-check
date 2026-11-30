"""Local folder integrity snapshots and drift reports."""

from .core import DriftError, compare, load_manifest, snapshot, validate_manifest

__all__ = ["DriftError", "compare", "load_manifest", "snapshot", "validate_manifest"]
__version__ = "0.1.0"
