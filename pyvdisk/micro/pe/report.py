"""Human and machine readable summaries of a parsed PE image."""
from __future__ import annotations

from .loader import PEInfo


def report(info):
    # type: (PEInfo) -> dict
    return {
        "machine": hex(info.machine),
        "sections": len(info.sections),
        "entry_point_rva": hex(info.entry_point_rva),
        "image_base": hex(info.image_base),
        "size_of_image": info.size_of_image,
        "subsystem": info.subsystem,
        "imports": [
            {"dll": item.dll, "functions": list(item.functions), "ordinals": list(item.ordinal_only)}
            for item in info.imports
        ],
        "relocations": len(info.relocations),
    }


def render_text(info):
    # type: (PEInfo) -> str
    lines = [
        "machine=%#x sections=%d" % (info.machine, info.number_of_sections),
        "entry=%#x image_base=%#x size_of_image=%#x" % (
            info.entry_point_rva,
            info.image_base,
            info.size_of_image,
        ),
    ]
    for section in info.sections:
        lines.append(
            "section %-8s va=%#x vsize=%#x raw=%#x rsize=%#x" % (
                section.name,
                section.virtual_address,
                section.virtual_size,
                section.raw_offset,
                section.raw_size,
            )
        )
    for item in info.imports:
        lines.append("import %s: %s" % (item.dll, ", ".join(item.functions) or "(ordinals only)"))
    lines.append("relocations=%d" % len(info.relocations))
    return "\n".join(lines)
