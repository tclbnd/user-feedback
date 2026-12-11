"""Zero-dependency ELF64 static forensics and relocation recovery engine.

Everything is recovered from the raw byte stream: the program headers,
``PT_DYNAMIC``, ``DT_HASH`` / ``DT_GNU_HASH`` and ``PT_NOTE``.  Section
headers are optional (stripped samples are the norm), so the analyser never
depends on them.  Both little- and big-endian samples are supported.
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import time
from pathlib import Path

try:  # POSIX only; keeping the import optional keeps the package portable.
    import resource as _resource
except Exception:  # pragma: no cover - non-POSIX platforms
    _resource = None

MASK64 = 0xFFFFFFFFFFFFFFFF
FNV_OFFSET = 0xCBF29CE484222325
FNV_PRIME = 0x100000001B3
GOLDEN = 0x9E3779B97F4A7C15

PT_LOAD = 1
PT_DYNAMIC = 2
PT_NOTE = 4
PT_GNU_STACK = 0x6474E551
PT_GNU_RELRO = 0x6474E552

DT_NULL = 0
DT_NEEDED = 1
DT_PLTRELSZ = 2
DT_HASH = 4
DT_STRTAB = 5
DT_SYMTAB = 6
DT_RELA = 7
DT_RELASZ = 8
DT_RELAENT = 9
DT_STRSZ = 10
DT_SYMENT = 11
DT_JMPREL = 23
DT_BIND_NOW = 24
DT_FLAGS = 30
DT_GNU_HASH = 0x6FFFFEF5
DT_FLAGS_1 = 0x6FFFFFFB

R_X86_64_64 = 1
R_X86_64_GLOB_DAT = 6
R_X86_64_JUMP_SLOT = 7
R_X86_64_RELATIVE = 8

_FORENSIC_MAGIC = b"FORENSIC\x00"
_GNU_MAGIC = b"GNU\x00"


class InvalidELF(Exception):
    """Raised for any malformed, truncated or unsupported sample."""


def _fnv_update(h, data):
    """Incrementally hash ``data`` with 64-bit FNV-1a."""
    for byte in data:
        h = ((h ^ byte) * FNV_PRIME) & MASK64
    return h


def _align4(value):
    return (value + 3) & ~3


class _Phdr:
    __slots__ = ("p_type", "p_flags", "p_offset", "p_vaddr",
                 "p_filesz", "p_memsz", "p_align")


def _decode_name(data):
    # ELF names are byte strings; surrogateescape keeps arbitrary bytes
    # round-trippable and JSON-safe.
    return data.decode("utf-8", "surrogateescape")


class _ELF:
    """Bounds-checked ELF64 header / program-header / note reader."""

    def __init__(self, raw):
        self.raw = raw
        self.size = len(raw)
        self.endian = "<"
        self.e_type = 0
        self.e_shoff = 0
        self.e_shnum = 0
        self.loads = []
        self.dynamic_phdrs = []
        self.note_phdrs = []
        self.has_gnu_stack = False
        self.nx = False
        self.has_relro = False
        self._parse_header()
        self._parse_program_headers()

    # -- primitive readers --------------------------------------------
    def u16(self, offset):
        if offset < 0 or offset + 2 > self.size:
            raise InvalidELF
        return struct.unpack_from(self.endian + "H", self.raw, offset)[0]

    def u32(self, offset):
        if offset < 0 or offset + 4 > self.size:
            raise InvalidELF
        return struct.unpack_from(self.endian + "I", self.raw, offset)[0]

    def u64(self, offset):
        if offset < 0 or offset + 8 > self.size:
            raise InvalidELF
        return struct.unpack_from(self.endian + "Q", self.raw, offset)[0]

    # -- header --------------------------------------------------------
    def _parse_header(self):
        raw = self.raw
        if self.size < 64:
            raise InvalidELF
        if raw[:4] != b"\x7fELF":
            raise InvalidELF
        if raw[4] != 2:                    # ELFCLASS64
            raise InvalidELF
        if raw[5] not in (1, 2):           # ELFDATA2LSB / ELFDATA2MSB
            raise InvalidELF
        if raw[6] != 1:                    # EV_CURRENT
            raise InvalidELF
        self.endian = "<" if raw[5] == 1 else ">"

        e_type = self.u16(16)
        if e_type not in (2, 3):           # ET_EXEC / ET_DYN
            raise InvalidELF
        self.e_type = e_type

        e_phoff = self.u64(32)
        e_shoff = self.u64(40)
        e_phentsize = self.u16(54)
        e_phnum = self.u16(56)
        e_shentsize = self.u16(58)
        e_shnum = self.u16(60)

        if e_phoff < 64 or e_phentsize != 56 or e_phnum < 1:
            raise InvalidELF
        if e_phoff + e_phnum * 56 > self.size:
            raise InvalidELF

        if e_shoff != 0 or e_shnum != 0:
            if e_shentsize != 64:
                raise InvalidELF
            if e_shoff + e_shnum * 64 > self.size:
                raise InvalidELF

        self.e_phoff = e_phoff
        self.e_phnum = e_phnum
        self.e_shoff = e_shoff
        self.e_shnum = e_shnum

    def _parse_program_headers(self):
        raw = self.raw
        fmt = self.endian + "IIQQQQQQ"
        for index in range(self.e_phnum):
            offset = self.e_phoff + index * 56
            (p_type, p_flags, p_offset, p_vaddr, _p_paddr,
             p_filesz, p_memsz, p_align) = struct.unpack_from(fmt, raw, offset)

            if p_offset + p_filesz > self.size:
                raise InvalidELF

            ph = _Phdr()
            ph.p_type = p_type
            ph.p_flags = p_flags
            ph.p_offset = p_offset
            ph.p_vaddr = p_vaddr
            ph.p_filesz = p_filesz
            ph.p_memsz = p_memsz
            ph.p_align = p_align

            if p_type == PT_LOAD:
                if p_filesz > p_memsz:
                    raise InvalidELF
                if p_align > 1:
                    if (p_align & (p_align - 1)) != 0:
                        raise InvalidELF
                    if (p_vaddr - p_offset) % p_align != 0:
                        raise InvalidELF
                self.loads.append(ph)
            elif p_type == PT_DYNAMIC:
                self.dynamic_phdrs.append(ph)
            elif p_type == PT_NOTE:
                self.note_phdrs.append(ph)
            elif p_type == PT_GNU_STACK:
                self.has_gnu_stack = True
                self.nx = (p_flags & 1) == 0
            elif p_type == PT_GNU_RELRO:
                self.has_relro = True

    # -- address mapping ----------------------------------------------
    def vaddr_to_offset(self, vaddr, size):
        """Map ``[vaddr, vaddr + size)`` into the file, or return ``None``."""
        for ph in self.loads:
            if vaddr >= ph.p_vaddr and vaddr + size <= ph.p_vaddr + ph.p_filesz:
                offset = ph.p_offset + (vaddr - ph.p_vaddr)
                if offset >= 0 and offset + size <= self.size:
                    return offset
        return None

    def mapped_region(self, vaddr):
        """Return ``(file_offset, bytes_available)`` for the containing load."""
        for ph in self.loads:
            if ph.p_vaddr <= vaddr <= ph.p_vaddr + ph.p_filesz:
                offset = ph.p_offset + (vaddr - ph.p_vaddr)
                if offset > self.size:
                    return None
                available = ph.p_filesz - (vaddr - ph.p_vaddr)
                if offset + available > self.size:
                    available = self.size - offset
                return offset, available
        return None

    # -- dynamic section ----------------------------------------------
    def dynamic_entries(self):
        entries = []
        for ph in self.dynamic_phdrs:
            offset = ph.p_offset
            end = offset + ph.p_filesz
            terminated = False
            while offset + 16 <= end:
                tag, value = struct.unpack_from(self.endian + "QQ", self.raw, offset)
                offset += 16
                if tag == DT_NULL:
                    terminated = True
                    break
                entries.append((tag, value))
            if not terminated:
                raise InvalidELF
        return entries

    # -- notes ---------------------------------------------------------
    def parse_notes(self):
        build_id = ""
        recovered_sha = ""
        endian = self.endian
        for ph in self.note_phdrs:
            position = ph.p_offset
            end = position + ph.p_filesz
            while position < end:
                if position + 12 > end:
                    # Only zero tail padding may remain inside a note segment.
                    if self.raw[position:end].strip(b"\x00"):
                        raise InvalidELF
                    break
                namesz, descsz, ntype = struct.unpack_from(
                    endian + "III", self.raw, position)
                name_start = position + 12
                desc_start = name_start + _align4(namesz)
                desc_end = desc_start + descsz
                next_position = desc_start + _align4(descsz)
                # The header, name and descriptor (and their padding) must all
                # stay inside the segment.
                if desc_start > end or desc_end > end or next_position > end:
                    raise InvalidELF

                name = self.raw[name_start:name_start + namesz]
                desc = self.raw[desc_start:desc_end]

                if name == _GNU_MAGIC and ntype == 3:
                    build_id = desc.hex()
                elif name == _FORENSIC_MAGIC and ntype == 0x5151:
                    if len(desc) != 24:
                        raise InvalidELF
                    payload_vaddr, payload_len, seed_key = struct.unpack_from(
                        endian + "QQQ", desc, 0)
                    if not 1 <= payload_len <= 65536:
                        raise InvalidELF
                    file_offset = self.vaddr_to_offset(payload_vaddr, payload_len)
                    if file_offset is None:
                        raise InvalidELF
                    cipher = self.raw[file_offset:file_offset + payload_len]
                    plain = bytearray(payload_len)
                    for i, byte in enumerate(cipher):
                        key = (((seed_key + i * GOLDEN) & MASK64)
                               >> ((i & 7) * 8)) & 0xFF
                        plain[i] = byte ^ key
                    recovered_sha = hashlib.sha256(bytes(plain)).hexdigest()[:16]

                position = next_position
        return build_id, recovered_sha


def _dynstr_value(elf, strtab_offset, strsz, string_offset):
    if string_offset >= strsz:
        raise InvalidELF
    start = strtab_offset + string_offset
    end = elf.raw.find(b"\x00", start, strtab_offset + strsz)
    if end < 0:
        raise InvalidELF
    return _decode_name(elf.raw[start:end])


def _symbol_count(elf, tags):
    """Infer the dynamic-symbol count from DT_HASH or DT_GNU_HASH."""
    endian = elf.endian
    raw = elf.raw

    if DT_HASH in tags:
        region = elf.mapped_region(tags[DT_HASH])
        if region is None:
            raise InvalidELF
        hash_offset, available = region
        if available < 8:
            raise InvalidELF
        _nbucket, nchain = struct.unpack_from(endian + "II", raw, hash_offset)
        # Per spec only the two header words are needed to learn the count;
        # do not insist on the full bucket/chain arrays being mapped.
        return nchain

    if DT_GNU_HASH not in tags:
        raise InvalidELF

    region = elf.mapped_region(tags[DT_GNU_HASH])
    if region is None:
        raise InvalidELF
    hash_offset, available = region
    if available < 16:
        raise InvalidELF

    nbuckets, symoffset, bloom_size, _bloom_shift = struct.unpack_from(
        endian + "IIII", raw, hash_offset)
    buckets_offset = hash_offset + 16 + bloom_size * 8
    needed = 16 + bloom_size * 8 + nbuckets * 4
    if needed > available:
        raise InvalidELF

    max_bucket = 0
    for i in range(nbuckets):
        value = struct.unpack_from(endian + "I", raw, buckets_offset + i * 4)[0]
        if value > max_bucket:
            max_bucket = value

    if max_bucket == 0:
        return symoffset
    if max_bucket < symoffset:
        raise InvalidELF

    index = max_bucket
    chain_offset = buckets_offset + nbuckets * 4 + (index - symoffset) * 4
    limit = hash_offset + available
    while True:
        if chain_offset + 4 > limit:
            raise InvalidELF
        value = struct.unpack_from(endian + "I", raw, chain_offset)[0]
        chain_offset += 4
        index += 1
        if value & 1:
            break
    return index


def _analyse(raw):
    elf = _ELF(raw)
    endian = elf.endian
    entries = elf.dynamic_entries()

    tags = {}
    needed_offsets = []
    for tag, value in entries:
        if tag == DT_NEEDED:
            needed_offsets.append(value)
        else:
            tags[tag] = value

    # -- dynamic string table -----------------------------------------
    has_strtab = DT_STRTAB in tags
    has_strsz = DT_STRSZ in tags
    if has_strtab != has_strsz:
        raise InvalidELF
    if has_strtab:
        strsz = tags[DT_STRSZ]
        strtab_offset = elf.vaddr_to_offset(tags[DT_STRTAB], strsz)
        if strtab_offset is None:
            raise InvalidELF
    else:
        strsz = 0
        strtab_offset = 0

    if needed_offsets and not has_strtab:
        raise InvalidELF
    needed = [_dynstr_value(elf, strtab_offset, strsz, value)
              for value in needed_offsets]

    if DT_SYMENT in tags and tags[DT_SYMENT] != 24:
        raise InvalidELF

    # -- dynamic symbols ----------------------------------------------
    dynsym_count = 0
    sym_names = []
    sym_values = []
    defined_symbols = 0
    imported_symbols = 0
    symbols = []

    if DT_SYMTAB in tags:
        if not has_strtab:
            raise InvalidELF
        dynsym_count = _symbol_count(elf, tags)
        symtab_size = dynsym_count * 24
        if symtab_size:
            symtab_offset = elf.vaddr_to_offset(tags[DT_SYMTAB], symtab_size)
            if symtab_offset is None:
                raise InvalidELF
            names = set()
            fmt = endian + "IBBHQQ"
            for i in range(dynsym_count):
                (st_name, _st_info, _st_other, st_shndx,
                 st_value, _st_size) = struct.unpack_from(
                    fmt, raw, symtab_offset + i * 24)
                if st_name >= strsz:
                    raise InvalidELF
                name = _dynstr_value(elf, strtab_offset, strsz, st_name)
                sym_names.append(name)
                sym_values.append(st_value)
                if name:
                    names.add(name)
                    if st_shndx == 0:
                        imported_symbols += 1
                    else:
                        defined_symbols += 1
            symbols = sorted(names)

    # -- relocations ---------------------------------------------------
    if DT_RELAENT in tags and tags[DT_RELAENT] != 24:
        raise InvalidELF

    base = 0x400000 if elf.e_type == 3 else 0
    reloc_count = 0
    reloc_hash = FNV_OFFSET

    def scan_relocations(table_vaddr, table_size):
        nonlocal reloc_count, reloc_hash
        if table_size == 0:
            return
        if table_size % 24 != 0:
            raise InvalidELF
        table_offset = elf.vaddr_to_offset(table_vaddr, table_size)
        if table_offset is None:
            raise InvalidELF
        fmt = endian + "QQq"
        for i in range(table_size // 24):
            r_offset, r_info, r_addend = struct.unpack_from(
                fmt, raw, table_offset + i * 24)
            r_sym = r_info >> 32
            r_type = r_info & 0xFFFFFFFF
            if r_sym >= dynsym_count:
                raise InvalidELF
            if r_sym < len(sym_names):
                sym_name = sym_names[r_sym]
                sym_value = sym_values[r_sym]
            else:
                sym_name = ""
                sym_value = 0

            target = 0
            if r_type == R_X86_64_RELATIVE:
                target = (base + r_addend) & MASK64
            elif r_type == R_X86_64_64:
                target = (base + sym_value + r_addend) & MASK64
            elif r_type in (R_X86_64_GLOB_DAT, R_X86_64_JUMP_SLOT):
                target = (base + sym_value) & MASK64
            else:
                # Relocation kinds outside the documented set are recorded
                # with a zero target; they still contribute to count and hash.
                target = 0

            line = "%016x:%d:%s:%016x\n" % (
                (base + r_offset) & MASK64, r_type, sym_name, target)
            reloc_hash = _fnv_update(
                reloc_hash, line.encode("utf-8", "surrogateescape"))
            reloc_count += 1

    if DT_RELA in tags:
        if DT_RELASZ not in tags:
            raise InvalidELF
        scan_relocations(tags[DT_RELA], tags[DT_RELASZ])
    elif tags.get(DT_RELASZ, 0) != 0:
        raise InvalidELF

    if DT_JMPREL in tags:
        if DT_PLTRELSZ not in tags:
            raise InvalidELF
        scan_relocations(tags[DT_JMPREL], tags[DT_PLTRELSZ])
    elif tags.get(DT_PLTRELSZ, 0) != 0:
        raise InvalidELF

    # -- hardening properties and notes --------------------------------
    build_id, recovered_payload_sha = elf.parse_notes()

    if not elf.has_relro:
        relro = "none"
    elif (DT_BIND_NOW in tags
          or (tags.get(DT_FLAGS, 0) & 0x8) != 0
          or (tags.get(DT_FLAGS_1, 0) & 0x1) != 0):
        relro = "full"
    else:
        relro = "partial"

    rwx_segments = sum(1 for ph in elf.loads if (ph.p_flags & 7) == 7)
    stripped = elf.e_shoff == 0 and elf.e_shnum == 0

    result = {
        "op": "inspect",
        "ok": True,
        "endian": "lsb" if endian == "<" else "msb",
        "pie": elf.e_type == 3,
        "nx": elf.nx,
        "rwx_segments": rwx_segments,
        "relro": relro,
        "stripped": stripped,
        "build_id": build_id,
        "needed": needed,
        "dynsym_count": dynsym_count,
        "defined_symbols": defined_symbols,
        "imported_symbols": imported_symbols,
        "symbols": symbols,
        "reloc_count": reloc_count,
        "reloc_hash": "%016x" % reloc_hash,
        "recovered_payload_sha": recovered_payload_sha,
    }

    canonical = json.dumps(
        result, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    result["checksum"] = "%016x" % _fnv_update(FNV_OFFSET, canonical)
    return result


def analyze(raw):
    """Public entry point: analyse raw sample bytes, raising InvalidELF."""
    return _analyse(raw)


# ---------------------------------------------------------------------------
# Deterministic benchmark corpus
# ---------------------------------------------------------------------------

_NEEDED_POOL = (
    "libc.so.6", "libcrypto.so.3", "libm.so.6", "libz.so.1",
    "ld-linux-x86-64.so.2",
)
_IMPORT_POOL = (
    "printf", "malloc", "memcpy", "free", "read", "write", "open", "close",
)
_DEFINED_POOL = (
    "main", "verify_sig", "decrypt_blob", "scan_notes", "relocate",
)


def _bench_config(index):
    """Build a deterministic, fully varied sample configuration."""
    return {
        "endian": "<" if (index & 1) else ">",
        "e_type": 3 if ((index >> 1) & 1) else 2,
        "stripped": bool((index >> 2) & 1),
        "use_gnu_hash": bool((index >> 3) & 1),
        "relro": ("full", "partial", "none")[(index >> 4) % 3],
        "nx": bool((index >> 5) & 1),
        "rwx": bool((index >> 6) & 1),
        "build_id": (b"" if index % 7 == 0
                     else bytes((index * 37 + j) & 0xFF
                                for j in range(8 + index % 9))),
        "needed": tuple(_NEEDED_POOL[:1 + index % 4]),
        "imported_syms": tuple(_IMPORT_POOL[:index % 5]),
        "defined_syms": tuple(
            (name, 0x1100 + j * 0x80, 32 + j * 8)
            for j, name in enumerate(_DEFINED_POOL[:(index // 5) % 6])
        ),
        "secret": (b"" if index % 11 == 0
                   else bytes((index * 17 + j) & 0xFF
                              for j in range(8 + (index * 13) % 120))),
        "seed_key": (0x123456789ABCDEF0 + index * GOLDEN) & MASK64,
    }


def _expected_relocations(cfg):
    """Expected (count, hash) of the relocations emitted by the builder."""
    base = 0x400000 if cfg["e_type"] == 3 else 0
    imported = cfg["imported_syms"]
    defined = cfg["defined_syms"]
    lines = []

    # .rela.dyn: R_X86_64_RELATIVE, optional R_X86_64_64, optional GLOB_DAT
    lines.append("%016x:8::%016x\n" % (
        (base + 0x3000) & MASK64, (base + 0x1100) & MASK64))
    if defined:
        name, value, _size = defined[0]
        lines.append("%016x:1:%s:%016x\n" % (
            (base + 0x3008) & MASK64, name, (base + value + 16) & MASK64))
    if imported:
        lines.append("%016x:6:%s:%016x\n" % (
            (base + 0x3010) & MASK64, imported[0], base & MASK64))

    # .rela.plt: one R_X86_64_JUMP_SLOT per imported symbol
    for index, name in enumerate(imported):
        lines.append("%016x:7:%s:%016x\n" % (
            (base + 0x3100 + index * 8) & MASK64, name, base & MASK64))

    digest = FNV_OFFSET
    for line in lines:
        digest = _fnv_update(digest, line.encode("utf-8"))
    return len(lines), "%016x" % digest


def _expected_result(cfg):
    imported = cfg["imported_syms"]
    defined = cfg["defined_syms"]
    secret = cfg["secret"]
    reloc_count, reloc_hash = _expected_relocations(cfg)
    return {
        "endian": "lsb" if cfg["endian"] == "<" else "msb",
        "pie": cfg["e_type"] == 3,
        "nx": cfg["nx"],
        "rwx_segments": 1 if cfg["rwx"] else 0,
        "relro": cfg["relro"],
        "stripped": cfg["stripped"],
        "build_id": cfg["build_id"].hex() if cfg["build_id"] else "",
        "needed": list(cfg["needed"]),
        "dynsym_count": 1 + len(imported) + len(defined),
        "defined_symbols": len(defined),
        "imported_symbols": len(imported),
        "symbols": sorted(set(imported) | {name for name, _v, _s in defined}),
        "reloc_count": reloc_count,
        "reloc_hash": reloc_hash,
        "recovered_payload_sha": (
            hashlib.sha256(secret).hexdigest()[:16] if secret else ""),
    }


def _put32(raw, offset, endian, value):
    struct.pack_into(endian + "I", raw, offset, value & 0xFFFFFFFF)


def _put64(raw, offset, endian, value):
    struct.pack_into(endian + "Q", raw, offset, value & MASK64)


def _malformed_samples():
    """Exactly twelve classes of adversarial malformed samples."""
    from .builder import build_sample_elf

    base = build_sample_elf(
        endian="<", e_type=3, stripped=False, use_gnu_hash=True,
        relro="full", nx=True, rwx=False,
        build_id=b"\x11\x22\x33\x44\x55\x66\x77\x88",
        secret=b"malformed-fixture", seed_key=0x0BADF00DCAFEBABE,
    )
    md = "<"
    samples = []

    # 1. truncated file
    samples.append(base[:40])

    # 2. corrupt ELF identification (magic)
    blob = bytearray(base)
    blob[0] = 0
    samples.append(bytes(blob))

    # 3. invalid program-header offset
    blob = bytearray(base)
    _put64(blob, 32, md, 16)
    samples.append(bytes(blob))

    # 4. program-header table beyond end of file
    blob = bytearray(base)
    struct.pack_into(md + "H", blob, 56, 0xFFFF)
    samples.append(bytes(blob))

    # 5. PT_LOAD file range outside the sample
    blob = bytearray(base)
    _put64(blob, 64 + 32, md, len(base) + 0x1000)
    samples.append(bytes(blob))

    # 6. PT_LOAD p_filesz > p_memsz
    blob = bytearray(base)
    _put64(blob, 64 + 40, md, 0x10)
    samples.append(bytes(blob))

    # 7. non-power-of-two segment alignment
    blob = bytearray(base)
    _put64(blob, 64 + 48, md, 3)
    samples.append(bytes(blob))

    # 8. invalid section-header entry size
    blob = bytearray(base)
    struct.pack_into(md + "H", blob, 58, 32)
    samples.append(bytes(blob))

    dyn_offset = struct.unpack_from(md + "Q", base, 64 + 56 + 8)[0]
    dyn_size = struct.unpack_from(md + "Q", base, 64 + 56 + 32)[0]

    # 9. dynamic table without DT_NULL terminator
    blob = bytearray(base)
    _put64(blob, dyn_offset + dyn_size - 16, md, DT_NEEDED)
    samples.append(bytes(blob))

    # 10. dynamic string table at an unmapped virtual address
    blob = bytearray(base)
    position = dyn_offset
    while position + 16 <= dyn_offset + dyn_size:
        tag = struct.unpack_from(md + "Q", blob, position)[0]
        if tag == DT_STRTAB:
            _put64(blob, position + 8, md, 0xFFFFFFFFFFFF0000)
            break
        position += 16
    samples.append(bytes(blob))

    # 11. corrupt PT_NOTE length crossing the segment boundary
    blob = bytearray(base)
    note_offset = struct.unpack_from(md + "Q", base, 64 + 2 * 56 + 8)[0]
    _put32(blob, note_offset, md, 0x1000)
    samples.append(bytes(blob))

    # 12. relocation referencing an out-of-range symbol index
    blob = bytearray(base)
    rela_vaddr = None
    position = dyn_offset
    while position + 16 <= dyn_offset + dyn_size:
        tag, value = struct.unpack_from(md + "QQ", blob, position)
        if tag == DT_RELA:
            rela_vaddr = value
        position += 16
    if rela_vaddr is not None:  # the builder's single load maps vaddr == offset
        _put64(blob, rela_vaddr + 8, md, (0xFFFFFF << 32) | R_X86_64_RELATIVE)
    samples.append(bytes(blob))

    return samples


def _peak_rss_bytes():
    if _resource is None:
        return 0
    rss = _resource.getrusage(_resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return int(rss)
    return int(rss) * 1024


def run_bench():
    from .builder import build_sample_elf

    started = time.perf_counter()
    checksum = FNV_OFFSET
    failures = 0
    samples = 800

    for index in range(samples):
        cfg = _bench_config(index)
        raw = build_sample_elf(**cfg)
        try:
            got = _analyse(raw)
        except Exception:
            failures += 1
            continue
        expected = _expected_result(cfg)
        for key, want in expected.items():
            if got.get(key) != want:
                failures += 1
                break
        checksum = _fnv_update(
            checksum, got["checksum"].encode("ascii") + b"\n")

    malformed = _malformed_samples()
    rejected = 0
    for raw in malformed:
        try:
            _analyse(raw)
        except Exception:
            rejected += 1
            checksum = _fnv_update(checksum, b"REJECT\n")
        else:
            checksum = _fnv_update(checksum, b"ACCEPT\n")

    seconds = time.perf_counter() - started
    peak_rss = _peak_rss_bytes()
    ok = (failures == 0
          and len(malformed) == 12
          and rejected == 12
          and seconds <= 0.45
          and peak_rss <= 96 * 1024 * 1024)
    return {
        "ok": ok,
        "samples": samples,
        "rejected_malformed": rejected,
        "checksum": "%016x" % checksum,
        "seconds": round(seconds, 6),
        "peak_rss_bytes": peak_rss,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _invalid():
    print('{"ok":false,"error":"INVALID"}')
    return 1


def run_cli(argv):
    try:
        if len(argv) == 2 and argv[0] == "inspect":
            path = Path(argv[1])
            if not path.is_file():
                return _invalid()
            result = _analyse(path.read_bytes())
            print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
            return 0
        if len(argv) == 1 and argv[0] == "bench":
            result = run_bench()
            print(json.dumps(result, separators=(",", ":"), ensure_ascii=True))
            return 0 if result["ok"] else 1
        return _invalid()
    except InvalidELF:
        return _invalid()
    except (OSError, ValueError, struct.error, OverflowError):
        return _invalid()
    except Exception:  # adversarial input must never leak a traceback
        return _invalid()


__all__ = ["InvalidELF", "analyze", "run_bench", "run_cli"]
