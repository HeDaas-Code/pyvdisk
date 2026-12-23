"""Parse PE/COFF headers, sections, imports and base relocations.

This is an analysis-only parser. It never maps or executes an image; loading a
PE into a Guest address space is a separate milestone.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from ..errors import ErrorCode, MSError


class PEError(MSError):
    """Raised when a byte string is not a structurally valid PE image."""

    def __init__(self, message, detail=None):
        super().__init__(ErrorCode.MS_EINVAL, message, detail=detail)


@dataclass(frozen=True)
class Section:
    name: str
    virtual_address: int
    virtual_size: int
    raw_offset: int
    raw_size: int
    characteristics: int


@dataclass(frozen=True)
class ImportDescriptor:
    dll: str
    functions: Tuple[str, ...] = ()
    ordinal_only: Tuple[int, ...] = ()


@dataclass(frozen=True)
class Relocation:
    page_rva: int
    type: int
    offset: int


@dataclass(frozen=True)
class PEInfo:
    machine: int
    number_of_sections: int
    timestamp: int
    entry_point_rva: int
    image_base: int
    size_of_image: int
    subsystem: int
    characteristics: int
    sections: Tuple[Section, ...] = ()
    imports: Tuple[ImportDescriptor, ...] = ()
    relocations: Tuple[Relocation, ...] = ()


def _need(data, offset, size):
    if offset < 0 or size < 0 or offset + size > len(data):
        raise PEError(
            "PE image is truncated",
            detail={"offset": offset, "size": size, "length": len(data)},
        )


def _u16(data, offset):
    _need(data, offset, 2)
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset):
    _need(data, offset, 4)
    return struct.unpack_from("<I", data, offset)[0]


def _u64(data, offset):
    _need(data, offset, 8)
    return struct.unpack_from("<Q", data, offset)[0]


def _cstring(data, offset, limit=4096):
    _need(data, offset, 1)
    end = data.find(b"\0", offset)
    if end < 0 or end - offset > limit:
        raise PEError("unterminated string in PE image", detail={"offset": offset})
    return data[offset:end].decode("ascii", "replace")


def _rva_to_offset(sections, rva, size, file_size):
    for section in sections:
        span = max(section.virtual_size, section.raw_size)
        if section.virtual_address <= rva < section.virtual_address + span:
            delta = rva - section.virtual_address
            if delta + size > section.raw_size:
                raise PEError(
                    "RVA points outside the section's raw data",
                    detail={"rva": rva, "section": section.name},
                )
            offset = section.raw_offset + delta
            _need_count = offset + size
            if _need_count > file_size:
                raise PEError(
                    "RVA maps past the end of the file",
                    detail={"rva": rva, "offset": offset},
                )
            return offset
    raise PEError("RVA is not mapped by any section", detail={"rva": rva})


def _parse_imports(data, sections, directory, ptr_size):
    if not directory or directory[0] == 0 or directory[1] == 0:
        return ()
    rva, size = directory
    offset = _rva_to_offset(sections, rva, size, len(data))
    imports = []
    for index in range(0, size, 20):
        base = offset + index
        _need(data, base, 20)
        original_first_thunk = _u32(data, base)
        name_rva = _u32(data, base + 12)
        first_thunk = _u32(data, base + 16)
        if original_first_thunk == 0 and name_rva == 0 and first_thunk == 0:
            break
        if name_rva == 0:
            raise PEError("import descriptor has no DLL name", detail={"index": index // 20})
        dll_offset = _rva_to_offset(sections, name_rva, 1, len(data))
        dll = _cstring(data, dll_offset)
        thunk_rva = original_first_thunk or first_thunk
        functions = []
        ordinals = []
        if thunk_rva:
            thunk_offset = _rva_to_offset(sections, thunk_rva, ptr_size, len(data))
            while True:
                _need(data, thunk_offset, ptr_size)
                value = _u64(data, thunk_offset) if ptr_size == 8 else _u32(data, thunk_offset)
                if value == 0:
                    break
                flag = 1 << (ptr_size * 8 - 1)
                if value & flag:
                    ordinals.append(value & 0xFFFF)
                else:
                    hint_offset = _rva_to_offset(sections, value & 0x7FFFFFFF, 2, len(data))
                    functions.append(_cstring(data, hint_offset + 2))
                thunk_offset += ptr_size
        imports.append(ImportDescriptor(dll=dll, functions=tuple(functions), ordinal_only=tuple(ordinals)))
    return tuple(imports)


def _parse_relocations(data, sections, directory):
    if not directory or directory[0] == 0 or directory[1] == 0:
        return ()
    rva, size = directory
    offset = _rva_to_offset(sections, rva, size, len(data))
    relocations = []
    consumed = 0
    while consumed + 8 <= size:
        base = offset + consumed
        page_rva = _u32(data, base)
        block_size = _u32(data, base + 4)
        if block_size < 8 or consumed + block_size > size:
            raise PEError("invalid base relocation block", detail={"block_size": block_size})
        entries = (block_size - 8) // 2
        for index in range(entries):
            raw = _u16(data, base + 8 + index * 2)
            relocations.append(Relocation(page_rva=page_rva, type=raw >> 12, offset=raw & 0x0FFF))
        consumed += block_size
    return tuple(relocations)


def parse_pe(data):
    # type: (bytes) -> PEInfo
    if not isinstance(data, (bytes, bytearray)):
        raise PEError("PE input must be bytes")
    data = bytes(data)
    _need(data, 0, 0x40)
    if data[0:2] != b"MZ":
        raise PEError("missing DOS MZ signature")
    pe_offset = _u32(data, 0x3C)
    _need(data, pe_offset, 24)
    if data[pe_offset:pe_offset + 4] != b"PE\0\0":
        raise PEError("missing PE signature", detail={"offset": pe_offset})
    coff = pe_offset + 4
    machine = _u16(data, coff)
    number_of_sections = _u16(data, coff + 2)
    timestamp = _u32(data, coff + 4)
    size_of_optional = _u16(data, coff + 16)
    characteristics = _u16(data, coff + 18)
    optional = coff + 20
    _need(data, optional, size_of_optional)
    magic = _u16(data, optional)
    if magic == 0x20B:
        ptr_size, image_base_off, dirs_off, directory_count_off = 8, 24, 112, 108
    elif magic == 0x10B:
        ptr_size, image_base_off, dirs_off, directory_count_off = 4, 28, 96, 92
    else:
        raise PEError("unknown optional header magic", detail={"magic": magic})
    if size_of_optional < dirs_off:
        raise PEError("optional header is too small", detail={"size": size_of_optional})
    entry_point = _u32(data, optional + 16)
    image_base = _u64(data, optional + image_base_off) if ptr_size == 8 else _u32(data, optional + image_base_off)
    size_of_image = _u32(data, optional + 56)
    subsystem = _u16(data, optional + 68)
    directory_count = _u32(data, optional + directory_count_off) if size_of_optional >= directory_count_off + 4 else 0
    directories = []
    for index in range(min(directory_count, 16)):
        base = optional + dirs_off + index * 8
        if base + 8 > optional + size_of_optional:
            break
        directories.append((_u32(data, base), _u32(data, base + 4)))
    section_table = optional + size_of_optional
    sections = []
    for index in range(number_of_sections):
        base = section_table + index * 40
        _need(data, base, 40)
        name = data[base:base + 8].rstrip(b"\0").decode("ascii", "replace")
        virtual_size = _u32(data, base + 8)
        virtual_address = _u32(data, base + 12)
        raw_size = _u32(data, base + 16)
        raw_offset = _u32(data, base + 20)
        section_characteristics = _u32(data, base + 36)
        sections.append(
            Section(
                name=name,
                virtual_address=virtual_address,
                virtual_size=virtual_size,
                raw_offset=raw_offset,
                raw_size=raw_size,
                characteristics=section_characteristics,
            )
        )
    import_directory = directories[1] if len(directories) > 1 else (0, 0)
    relocation_directory = directories[5] if len(directories) > 5 else (0, 0)
    return PEInfo(
        machine=machine,
        number_of_sections=number_of_sections,
        timestamp=timestamp,
        entry_point_rva=entry_point,
        image_base=image_base,
        size_of_image=size_of_image,
        subsystem=subsystem,
        characteristics=characteristics,
        sections=tuple(sections),
        imports=_parse_imports(data, sections, import_directory, ptr_size),
        relocations=_parse_relocations(data, sections, relocation_directory),
    )
