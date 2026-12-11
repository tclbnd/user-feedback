"""Deterministic ELF64 synthetic binary builder for tests and benchmarks."""
import struct

MASK64 = 0xFFFFFFFFFFFFFFFF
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


def encrypt_forensic(plain: bytes, seed_key: int) -> bytes:
    out = bytearray(len(plain))
    for i, b in enumerate(plain):
        k = (((seed_key + i * 0x9E3779B97F4A7C15) & MASK64) >> ((i & 7) * 8)) & 0xFF
        out[i] = b ^ k
    return bytes(out)


def _align4(b: bytes) -> bytes:
    rem = len(b) & 3
    return b if rem == 0 else b + b"\x00" * (4 - rem)


def _make_note(endian: str, name: bytes, desc: bytes, ntype: int) -> bytes:
    return struct.pack(endian + "III", len(name), len(desc), ntype) + _align4(name) + _align4(desc)


def build_sample_elf(
    endian: str = "<",
    e_type: int = 3,
    stripped: bool = True,
    use_gnu_hash: bool = True,
    relro: str = "full",
    nx: bool = True,
    rwx: bool = False,
    build_id: bytes = b"\xde\xad\xbe\xef\x01\x23\x45\x67",
    needed=("libc.so.6", "libcrypto.so.3"),
    defined_syms=(("main", 0x1100, 64), ("verify_sig", 0x1180, 48)),
    imported_syms=("printf", "malloc"),
    secret: bytes = b"forensic_marker_v1",
    seed_key: int = 0x123456789ABCDEF0,
) -> bytes:
    assert endian in ("<", ">")
    # Build dynstr
    strtab = bytearray(b"\x00")
    str_off = {}

    def add_str(s: str) -> int:
        if s in str_off:
            return str_off[s]
        off = len(strtab)
        strtab.extend(s.encode("utf-8") + b"\x00")
        str_off[s] = off
        return off

    needed_offs = [add_str(lib) for lib in needed]
    # Symbol order: STN_UNDEF, imported (undef, st_shndx=0), defined (st_shndx=1)
    sym_specs = [("", 0, 0, 0, 0)]
    for name in imported_syms:
        sym_specs.append((name, 0x12, 0, 0, 0))
    for name, val, sz in defined_syms:
        sym_specs.append((name, 0x12, 1, val, sz))

    sym_entries = bytearray()
    for name, info, shndx, val, sz in sym_specs:
        noff = add_str(name) if name else 0
        sym_entries.extend(struct.pack(endian + "IBBHQQ", noff, info, 0, shndx, val, sz))

    nsyms = len(sym_specs)
    symoffset = 1 + len(imported_syms)

    # Build DT_GNU_HASH or DT_HASH
    if use_gnu_hash:
        nbuckets = 2
        bloom_size = 1
        bloom_shift = 6
        def_count = nsyms - symoffset
        if def_count > 0:
            buckets = [symoffset, 0]
            chains = [0x11223340 | (1 if i == def_count - 1 else 0) for i in range(def_count)]
        else:
            buckets = [0, 0]
            chains = []
        hash_blob = (
            struct.pack(endian + "IIII", nbuckets, symoffset, bloom_size, bloom_shift)
            + struct.pack(endian + "Q", 1)
            + struct.pack(endian + f"{nbuckets}I", *buckets)
            + (struct.pack(endian + f"{len(chains)}I", *chains) if chains else b"")
        )
    else:
        nbucket = 1
        nchain = nsyms
        hash_blob = struct.pack(endian + "II", nbucket, nchain) + struct.pack(endian + f"{nbucket + nchain}I", *([0] * (nbucket + nchain)))

    # Build rela.dyn and rela.plt
    rela_dyn = bytearray()
    rela_dyn.extend(struct.pack(endian + "QQq", 0x3000, (0 << 32) | 8, 0x1100))  # R_X86_64_RELATIVE
    if nsyms > symoffset:
        rela_dyn.extend(struct.pack(endian + "QQq", 0x3008, (symoffset << 32) | 1, 16))  # R_X86_64_64
    if len(imported_syms) >= 1:
        rela_dyn.extend(struct.pack(endian + "QQq", 0x3010, (1 << 32) | 6, 0))  # R_X86_64_GLOB_DAT

    rela_plt = bytearray()
    for idx in range(len(imported_syms)):
        rela_plt.extend(struct.pack(endian + "QQq", 0x3100 + idx * 8, ((1 + idx) << 32) | 7, 0))  # JUMP_SLOT

    # Layout in single/double PT_LOAD starting at file offset 0x0, vaddr 0x0, page align 0x1000
    # 0x000..0x03f: Elf64_Ehdr (64 bytes)
    # 0x040..0x1ff: Program headers (up to 6 * 56 = 336 bytes -> 0x190)
    # 0x200..: dynstr, symtab, hash, rela_dyn, rela_plt, encrypted_secret, notes, dynamic
    base_data_off = 0x200
    cur = base_data_off
    blobs = []

    def place(data: bytes, align: int = 8) -> int:
        nonlocal cur
        pad = (align - (cur % align)) % align
        if pad:
            blobs.append(b"\x00" * pad)
            cur += pad
        off = cur
        blobs.append(data)
        cur += len(data)
        return off

    strtab_off = place(bytes(strtab), 8)
    symtab_off = place(bytes(sym_entries), 8)
    hash_off = place(hash_blob, 8)
    rela_dyn_off = place(bytes(rela_dyn), 8)
    rela_plt_off = place(bytes(rela_plt), 8)

    secret_off = 0
    if secret:
        enc = encrypt_forensic(secret, seed_key)
        secret_off = place(enc, 8)

    # Notes
    note_bytes = bytearray()
    if build_id:
        note_bytes.extend(_make_note(endian, b"GNU\x00", build_id, 3))
    if secret:
        fdesc = struct.pack(endian + "QQQ", secret_off, len(secret), seed_key & MASK64)
        note_bytes.extend(_make_note(endian, b"FORENSIC\x00", fdesc, 0x5151))
    note_off = place(bytes(note_bytes), 4) if note_bytes else 0

    # Dynamic table
    dyn_entries = []
    for noff in needed_offs:
        dyn_entries.append((DT_NEEDED, noff))
    dyn_entries.append((DT_STRTAB, strtab_off))
    dyn_entries.append((DT_STRSZ, len(strtab)))
    dyn_entries.append((DT_SYMTAB, symtab_off))
    dyn_entries.append((DT_SYMENT, 24))
    dyn_entries.append((DT_GNU_HASH if use_gnu_hash else DT_HASH, hash_off))
    dyn_entries.append((DT_RELA, rela_dyn_off))
    dyn_entries.append((DT_RELASZ, len(rela_dyn)))
    dyn_entries.append((DT_RELAENT, 24))
    if rela_plt:
        dyn_entries.append((DT_JMPREL, rela_plt_off))
        dyn_entries.append((DT_PLTRELSZ, len(rela_plt)))
    if relro == "full":
        dyn_entries.append((DT_BIND_NOW, 1))
        dyn_entries.append((DT_FLAGS_1, 0x1 | (0x08000000 if e_type == 3 else 0)))
    elif e_type == 3:
        dyn_entries.append((DT_FLAGS_1, 0x08000000))
    dyn_entries.append((DT_NULL, 0))

    dyn_blob = b"".join(struct.pack(endian + "QQ", t, v) for t, v in dyn_entries)
    dyn_off = place(dyn_blob, 8)

    body = b"".join(blobs)
    total_load_sz = base_data_off + len(body)

    # Optional dummy Section Headers if not stripped
    sh_off = 0
    sh_num = 0
    sh_blob = b""
    if not stripped:
        pad = (8 - (total_load_sz % 8)) % 8
        sh_off = total_load_sz + pad
        sh_num = 2
        # Null section + dummy .text section
        sh_blob = (b"\x00" * pad) + (b"\x00" * 64) + struct.pack(endian + "IIQQQQIIQQ", 0, 1, 6, 0x200, 0x200, 16, 0, 0, 16, 0)

    # Program headers
    phdrs = []
    load_flags = 7 if rwx else 5  # RWX vs RX
    phdrs.append(struct.pack(endian + "IIQQQQQQ", PT_LOAD, load_flags, 0, 0, 0, total_load_sz, total_load_sz + 0x100, 0x1000))
    phdrs.append(struct.pack(endian + "IIQQQQQQ", PT_DYNAMIC, 6, dyn_off, dyn_off, dyn_off, len(dyn_blob), len(dyn_blob), 8))
    if note_bytes:
        phdrs.append(struct.pack(endian + "IIQQQQQQ", PT_NOTE, 4, note_off, note_off, note_off, len(note_bytes), len(note_bytes), 4))
    stack_flags = 6 if nx else 7
    phdrs.append(struct.pack(endian + "IIQQQQQQ", PT_GNU_STACK, stack_flags, 0, 0, 0, 0, 0, 16))
    if relro in ("partial", "full"):
        phdrs.append(struct.pack(endian + "IIQQQQQQ", PT_GNU_RELRO, 4, dyn_off, dyn_off, dyn_off, len(dyn_blob), len(dyn_blob), 1))

    ph_blob = b"".join(phdrs)
    assert 64 + len(ph_blob) <= base_data_off

    ei_data = 1 if endian == "<" else 2
    e_ident = b"\x7fELF" + bytes([2, ei_data, 1, 0]) + b"\x00" * 8
    ehdr = e_ident + struct.pack(
        endian + "HHIQQQIHHHHHH",
        e_type,
        62,      # EM_X86_64
        1,       # EV_CURRENT
        0x1100,  # e_entry
        64,      # e_phoff
        sh_off,  # e_shoff
        0,       # e_flags
        64,      # e_ehsize
        56,      # e_phentsize
        len(phdrs),
        64 if sh_num else 0,
        sh_num,
        0,
    )
    assert len(ehdr) == 64
    header_pad = b"\x00" * (base_data_off - len(ehdr) - len(ph_blob))
    return ehdr + ph_blob + header_pad + body + sh_blob
