"""PE parser: headers, sections, imports, relocations and malformed input."""
from __future__ import annotations

import struct

import pytest

from pyvdisk.micro.pe import parse_pe, render_text, report
from pyvdisk.micro.pe.loader import PEError


def build_pe():
    data = bytearray(0x1800)
    data[0:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x40)
    data[0x40:0x44] = b"PE\0\0"
    coff = 0x44
    struct.pack_into("<H", data, coff, 0x8664)
    struct.pack_into("<H", data, coff + 2, 1)
    struct.pack_into("<H", data, coff + 16, 0xF0)
    optional = coff + 20
    struct.pack_into("<H", data, optional, 0x20B)
    struct.pack_into("<I", data, optional + 16, 0x1000)
    struct.pack_into("<Q", data, optional + 24, 0x140000000)
    struct.pack_into("<I", data, optional + 56, 0x3000)
    struct.pack_into("<H", data, optional + 68, 3)
    struct.pack_into("<I", data, optional + 108, 16)
    struct.pack_into("<II", data, optional + 112 + 8, 0x2000, 0x28)
    struct.pack_into("<II", data, optional + 112 + 40, 0x2100, 12)
    section = optional + 0xF0
    data[section:section + 8] = b".text\0\0\0"
    struct.pack_into("<I", data, section + 8, 0x2000)
    struct.pack_into("<I", data, section + 12, 0x1000)
    struct.pack_into("<I", data, section + 16, 0x1700)
    struct.pack_into("<I", data, section + 20, 0x200)
    struct.pack_into("<I", data, section + 36, 0x60000020)
    # import descriptor at RVA 0x2000 -> file 0x1200
    struct.pack_into("<IIIII", data, 0x1200, 0x2200, 0, 0, 0x2300, 0x2200)
    # thunk array at RVA 0x2200 -> file 0x1400
    struct.pack_into("<Q", data, 0x1400, 0x2400)
    struct.pack_into("<Q", data, 0x1408, 0)
    # DLL name at RVA 0x2300 -> file 0x1500
    data[0x1500:0x150D] = b"KERNEL32.dll\0"
    # hint/name at RVA 0x2400 -> file 0x1600
    struct.pack_into("<H", data, 0x1600, 0)
    data[0x1602:0x160E] = b"ExitProcess\0"
    # relocation block at RVA 0x2100 -> file 0x1300
    struct.pack_into("<II", data, 0x1300, 0x1000, 12)
    struct.pack_into("<HH", data, 0x1308, 0xA000, 0x3004)
    return bytes(data)


def test_headers_and_sections():
    info = parse_pe(build_pe())
    assert info.machine == 0x8664
    assert info.number_of_sections == 1
    assert info.entry_point_rva == 0x1000
    assert info.image_base == 0x140000000
    assert info.size_of_image == 0x3000
    assert info.subsystem == 3
    assert info.sections[0].name == ".text"
    assert info.sections[0].virtual_address == 0x1000
    assert info.sections[0].raw_offset == 0x200


def test_imports_and_relocations():
    info = parse_pe(build_pe())
    assert len(info.imports) == 1
    assert info.imports[0].dll == "KERNEL32.dll"
    assert info.imports[0].functions == ("ExitProcess",)
    assert info.imports[0].ordinal_only == ()
    assert len(info.relocations) == 2
    assert info.relocations[0].page_rva == 0x1000
    assert info.relocations[0].type == 0xA
    assert info.relocations[1].offset == 4


def test_report_shapes():
    info = parse_pe(build_pe())
    payload = report(info)
    assert payload["machine"] == "0x8664"
    assert payload["sections"] == 1
    assert payload["imports"][0]["dll"] == "KERNEL32.dll"
    text = render_text(info)
    assert "KERNEL32.dll" in text
    assert "relocations=2" in text


def test_malformed_images_raise_pe_error():
    with pytest.raises(PEError):
        parse_pe(b"not a pe")
    with pytest.raises(PEError):
        parse_pe(b"MZ" + b"\0" * 0x3C)
    good = bytearray(build_pe())
    struct.pack_into("<I", good, 0x3C, 0xFFFF)
    with pytest.raises(PEError):
        parse_pe(bytes(good))
