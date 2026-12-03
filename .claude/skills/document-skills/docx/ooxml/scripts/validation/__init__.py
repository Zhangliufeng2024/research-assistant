"""OOXML validation shim for document-skills/docx -> _shared/ooxml."""
from pathlib import Path
import sys

_SHARED_VAL = Path(__file__).resolve().parents[5] / "_shared" / "ooxml" / "scripts" / "validation"
_SHARED_SCRIPTS = _SHARED_VAL.parent
if str(_SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SHARED_SCRIPTS))
if str(_SHARED_VAL) not in __path__:
    __path__.insert(0, str(_SHARED_VAL))

from .base import BaseSchemaValidator  # noqa: E402
from .docx import DOCXSchemaValidator  # noqa: E402
from .pptx import PPTXSchemaValidator  # noqa: E402
from .redlining import RedliningValidator  # noqa: E402

__all__ = [
    "BaseSchemaValidator",
    "DOCXSchemaValidator",
    "PPTXSchemaValidator",
    "RedliningValidator",
]
