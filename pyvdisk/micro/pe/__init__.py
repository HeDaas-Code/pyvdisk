"""Read-only PE/COFF parser (P5 scope: analysis, not execution)."""
from .loader import (
    PEError,
    PEInfo,
    ImportDescriptor,
    Relocation,
    Section,
    parse_pe,
)
from .report import render_text, report

__all__ = [
    "PEError",
    "PEInfo",
    "ImportDescriptor",
    "Relocation",
    "Section",
    "parse_pe",
    "render_text",
    "report",
]
