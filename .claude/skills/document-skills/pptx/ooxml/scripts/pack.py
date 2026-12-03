#!/usr/bin/env python3
"""OOXML pack shim for document-skills/pptx -> _shared/ooxml/scripts/pack.py."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_TARGET = Path(__file__).resolve().parents[4] / "_shared" / "ooxml" / "scripts" / "pack.py"
_SPEC = spec_from_file_location("_shared_ooxml_pack", _TARGET)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)

pack_document = _MOD.pack_document
validate_document = _MOD.validate_document
condense_xml = _MOD.condense_xml
main = _MOD.main

if __name__ == "__main__":
    main()
