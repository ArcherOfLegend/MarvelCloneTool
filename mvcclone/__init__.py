"""Clone UMvC3 characters into Clone Engine slots."""

__version__ = "1.2.32"

from .arc import (
    Arc, ArcEntry, read_arc, read_arc_paths, unpack, verify_roundtrip, write_arc,
)
from .clone import (
    CloneSpec, NameBounds, detect_base_name, find_sources, install, name_bounds, run,
)
from .rename import replace
from .scan import scan_arc_paths, scan_tree

__all__ = [
    "Arc", "ArcEntry", "read_arc", "read_arc_paths", "write_arc", "unpack",
    "verify_roundtrip",
    "CloneSpec", "NameBounds", "run", "install", "find_sources", "detect_base_name",
    "name_bounds",
    "replace", "scan_tree", "scan_arc_paths",
]
