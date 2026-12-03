#!/usr/bin/env python3
"""OOXML validate shim for document-skills/docx -> _shared/ooxml/scripts/validate.py."""
from pathlib import Path
import runpy
import sys

_SHARED_SCRIPTS = Path(__file__).resolve().parents[4] / "_shared" / "ooxml" / "scripts"
if str(_SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SHARED_SCRIPTS))

if __name__ == "__main__":
    runpy.run_path(str(_SHARED_SCRIPTS / "validate.py"), run_name="__main__")
