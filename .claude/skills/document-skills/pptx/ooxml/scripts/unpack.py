#!/usr/bin/env python3
"""OOXML unpack shim for document-skills/pptx -> _shared/ooxml/scripts/unpack.py."""
from pathlib import Path
import runpy

_TARGET = Path(__file__).resolve().parents[4] / "_shared" / "ooxml" / "scripts" / "unpack.py"
if __name__ == "__main__":
    runpy.run_path(str(_TARGET), run_name="__main__")
