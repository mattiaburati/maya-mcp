"""Compatibility entry point for the installed Maya UV skill."""
import os
import sys
from pathlib import Path

bundled = Path(__file__).resolve().parents[3] / "src"
source = Path(os.environ["MAYAMCP_SRC"]) if "MAYAMCP_SRC" in os.environ else bundled
if not (source / "maya_review" / "uv_flow.py").is_file():
    raise ImportError("Set MAYAMCP_SRC to the MayaMCP src folder containing maya_review/uv_flow.py")
sys.path.insert(0, str(source))
try:
    from maya_review.uv_flow import Topology, audit, components, edge, orient, overlaps, snapshot
finally:
    sys.path.pop(0)
