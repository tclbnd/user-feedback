"""TAR 归档头解析与安全审计引擎。

严格遵循 POSIX.1-1988 USTAR 与 POSIX.1-2001 PAX 规范：

* 512 字节定长块、USTAR 校验和（含历史有符号兼容模式）；
* 八进制与 GNU base-256 数值字段解析；
* USTAR ``prefix``/``name`` 路径拼接；
* PAX ``x``（单条目作用域）/``g``（全局作用域）长度前缀扩展记录，
  覆盖 ``path``/``linkpath``/``size``/``uid``/``gid``；
* 绝对路径、目录穿越、软硬链接逃逸、规范化重复路径与缺失双全零
  EOF 结束块等安全诊断。
"""

import posixpath

# 致命错误码
INVALID_HEX = "INVALID_HEX"
UNALIGNED_ARCHIVE = "UNALIGNED_ARCHIVE"
TRUNCATED_ARCHIVE = "TRUNCATED_ARCHIVE"
BAD_CHECKSUM = "BAD_CHECKSUM"
INVALID_NUMBER = "INVALID_NUMBER"
INVALID_PAX = "INVALID_PAX"

# 非致命安全诊断码
ABSOLUTE_PATH = "ABSOLUTE_PATH"
PATH_TRAVERSAL = "PATH_TRAVERSAL"
LINK_ESCAPE = "LINK_ESCAPE"
DUPLICATE_PATH = "DUPLICATE_PATH"
MISSING_EOF_BLOCKS = "MISSING_EOF_BLOCKS"

BLOCK_SIZE = 512
ZERO_BLOCK = b"\x00" * BLOCK_SIZE

# POSIX.1-2001 PAX 支持的数值/字符串覆盖键
_PAX_STR_KEYS = ("path", "linkpath")
_PAX_NUM_KEYS = ("size", "uid", "gid")
_PAX_KNOWN_KEYS = frozenset(_PAX_STR_KEYS + _PAX_NUM_KEYS)

TYPE_MAP = {
    b"0": "file",
    b"\x00": "file",      # 历史归档以 NUL 表示普通文件
    b"1": "hardlink",
    b"2": "symlink",
    b"3": "other",        # 字符设备
    b"4": "other",        # 块设备
    b"5": "dir",
    b"6": "other",        # FIFO
    b"7": "other",        # 连续文件
    b"x": "other",        # PAX 单条目扩展头（单独处理，不产出条目）
    b"g": "other",        # PAX 全局扩展头（单独处理，不产出条目）
}


def _err(code):
    """构造致命错误返回体。"""
    return {
        "op": "inspect_archive",
        "ok": False,
        "error_code": code,
        "entries": [],
        "diagnostics": [],
    }


def _cstr(raw):
    """按 NUL 截断并以 UTF-8（替换模式）解码头部字符串字段。"""
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")


def _parse_number(raw):
    """解析 USTAR 数值字段（八进制或 GNU base-256）。

    * 首字节置高位（0x80）即 GNU base-256 编码：0x80 为非负数，
      0xFF 为负数；``size``/``uid``/``gid`` 不接受负值。
    * 否则为八进制 ASCII 字段，允许 NUL 与空格填充；出现其它非法
      字符时抛出 :class:`ValueError`（由调用方映射为 INVALID_NUMBER）。
    """
    if not raw:
        return 0
    if raw[0] & 0x80:
        # GNU base-256：首字节低 7 位为符号/续位标记
        if raw[0] == 0xFF:
            raise ValueError("negative base-256 number")
        if raw[0] != 0x80:
            raise ValueError("invalid base-256 marker")
        return int.from_bytes(raw[1:], byteorder="big", signed=False)
    text = raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    if not text:
        return 0
    if any(ch not in "01234567" for ch in text):
        raise ValueError("invalid octal number: %r" % text)
    return int(text, 8)


def _check_checksum(block, allow_signed):
    """校验 USTAR 头部校验和。

    校验和字段（偏移 148，8 字节）参与计算时按 8 个空格占位；存储
    值为 6 位八进制 + NUL/空格。默认仅接受无符号和，
    ``allow_signed=True`` 时额外兼容历史有符号实现。
    """
    unsigned = sum(block[:148]) + 8 * ord(" ") + sum(block[156:])
    signed = (
        sum(b if b < 128 else b - 256 for b in block[:148])
        + 8 * ord(" ")
        + sum(b if b < 128 else b - 256 for b in block[156:])
    )
    try:
        stored = _parse_number(block[148:156])
    except ValueError:
        return False
    if stored == unsigned:
        return True
    if allow_signed and stored == signed:
        return True
    return False


def _parse_pax_records(payload):
    """解析 PAX 长度前缀扩展记录。

    记录格式为 ``"%d %s=%s\\n"``，十进制长度覆盖整条记录（含末尾
    换行）。仅提取 ``path``/``linkpath``/``size``/``uid``/``gid``，
    其它键（含 ``atime``、厂商命名空间键等）按规范忽略。任何结构
    或数值非法时抛出 :class:`ValueError`。
    """
    attrs = {}
    pos = 0
    total = len(payload)
    while pos < total:
        # 定位长度与关键字之间的空格
        sp = payload.find(b" ", pos)
        if sp == -1:
            raise ValueError("pax record missing length separator")
        try:
            length = int(payload[pos:sp].decode("ascii"))
        except ValueError:
            raise ValueError("pax record has non-numeric length")
        if length <= 0 or pos + length > total:
            raise ValueError("pax record length out of range")
        record = payload[pos:pos + length]
        if not record.endswith(b"\n"):
            raise ValueError("pax record not newline terminated")
        eq = record.find(b"=", sp - pos)
        if eq == -1:
            raise ValueError("pax record missing '='")
        keyword = record[sp - pos + 1:eq].decode("utf-8", errors="replace")
        value = record[eq + 1:-1]  # 去掉 '=' 与末尾 '\n'
        if keyword in _PAX_STR_KEYS:
            attrs[keyword] = value.decode("utf-8", errors="replace")
        elif keyword in _PAX_NUM_KEYS:
            text = value.decode("ascii", errors="replace")
            if not text or not text.isdigit():
                raise ValueError("pax %s must be non-negative decimal" % keyword)
            attrs[keyword] = int(text)
        # 未知键按 POSIX 规定忽略
        pos += length
    return attrs


def _norm(path):
    """词法规范化路径：折叠重复分隔符与 ``.``/``..``，保留前导 ``/``。"""
    return posixpath.normpath(path)


def inspect_archive(hex_str, allow_signed_checksum=False):
    """解析单个 TAR 归档（hex 字符串）并返回审计结果。"""
    try:
        raw = bytes.fromhex(hex_str)
    except ValueError:
        return _err(INVALID_HEX)

    # 归档必须由整数个 512 字节块构成
    if len(raw) % BLOCK_SIZE != 0:
        return _err(UNALIGNED_ARCHIVE)

    entries = []
    diagnostics = set()
    seen_paths = set()

    # PAX 作用域：g 头累积为全局属性，x 头仅作用于紧随其后的一个实体
    global_pax = {}
    local_pax = {}

    offset = 0
    end_offset = None  # 首个全零块（EOF 起点）的偏移

    while offset + BLOCK_SIZE <= len(raw):
        block = raw[offset:offset + BLOCK_SIZE]
        if block == ZERO_BLOCK:
            end_offset = offset
            break
        offset += BLOCK_SIZE

        # 1) 头部校验和（全零块已在上方豁免）
        if not _check_checksum(block, allow_signed_checksum):
            return _err(BAD_CHECKSUM)

        # 2) 数值字段：八进制 / GNU base-256
        try:
            uid = _parse_number(block[108:116])
            gid = _parse_number(block[116:124])
            size = _parse_number(block[124:136])
        except ValueError:
            return _err(INVALID_NUMBER)
        if uid < 0 or gid < 0 or size < 0:
            return _err(INVALID_NUMBER)

        typeflag = block[156:157]
        etype = TYPE_MAP.get(typeflag, "other")
        header_name = _cstr(block[0:100])
        header_prefix = _cstr(block[345:500])
        header_link = _cstr(block[157:257])

        # 3) 数据区必须完整落在归档内（含全零块落在数据区中的情形，
        #    此时不得将该全零块误识别为 EOF 结束块）
        data_len = (size + BLOCK_SIZE - 1) // BLOCK_SIZE * BLOCK_SIZE
        data_end = offset + data_len
        if data_end > len(raw):
            return _err(TRUNCATED_ARCHIVE)
        payload = raw[offset:offset + size]
        offset = data_end

        # 4) PAX 扩展头：自身不计入 entries，仅更新作用域属性
        if typeflag in (b"x", b"g"):
            try:
                attrs = _parse_pax_records(payload)
            except ValueError:
                return _err(INVALID_PAX)
            if typeflag == b"g":
                global_pax.update(attrs)
            else:
                local_pax = dict(attrs)
            continue

        # 5) 合并 PAX 作用域：单条目 x 头优先于全局 g 头，
        #    二者均优先于 USTAR 头部字段
        merged_pax = dict(global_pax)
        merged_pax.update(local_pax)
        local_pax = {}  # x 头为一次性作用域

        # 6) 路径：USTAR prefix/name 拼接，PAX path 整体覆盖
        if header_prefix:
            base_path = header_prefix + "/" + header_name
        else:
            base_path = header_name
        final_path = merged_pax.get("path", base_path)
        final_link = merged_pax.get("linkpath", header_link)
        final_size = merged_pax.get("size", size)
        final_uid = merged_pax.get("uid", uid)
        final_gid = merged_pax.get("gid", gid)

        # 7) 安全诊断：绝对路径与目录穿越
        stripped = final_path.lstrip("/")
        if final_path.startswith("/"):
            diagnostics.add(ABSOLUTE_PATH)
        if any(part == ".." for part in _norm(stripped).split("/")):
            diagnostics.add(PATH_TRAVERSAL)

        # 8) 安全诊断：软/硬链接逃逸（绝对目标或解析后越出根目录）
        if etype in ("symlink", "hardlink"):
            if final_link.startswith("/"):
                diagnostics.add(LINK_ESCAPE)
            else:
                base_dir = final_path.rsplit("/", 1)[0] if "/" in final_path else ""
                resolved = _norm((base_dir + "/" + final_link).strip("/"))
                if resolved.startswith("../") or resolved == ".." or resolved.startswith("/"):
                    diagnostics.add(LINK_ESCAPE)

        # 9) 安全诊断：规范化后重复路径
        norm_key = _norm(stripped)
        if norm_key in seen_paths:
            diagnostics.add(DUPLICATE_PATH)
        else:
            seen_paths.add(norm_key)

        entries.append({
            "path": final_path,
            "type": etype,
            "size": final_size,
            "linkpath": final_link if etype in ("symlink", "hardlink") else None,
            "uid": final_uid,
            "gid": final_gid,
            "pax_keys": sorted(k for k in merged_pax if k in _PAX_KNOWN_KEYS),
        })

    # 10) 安全诊断：双全零 EOF 结束块（结束块之后的冗余数据不再追究）
    has_eof = (
        end_offset is not None
        and len(raw) >= end_offset + 2 * BLOCK_SIZE
        and raw[end_offset:end_offset + 2 * BLOCK_SIZE] == ZERO_BLOCK * 2
    )
    if not has_eof:
        diagnostics.add(MISSING_EOF_BLOCKS)

    return {
        "op": "inspect_archive",
        "ok": True,
        "error_code": None,
        "entries": entries,
        "diagnostics": sorted(diagnostics),
    }


def run_scenario(operations):
    """顺序执行一个场景中的全部 inspect_archive 操作。"""
    return [
        inspect_archive(item["hex"], item.get("allow_signed_checksum", False))
        for item in operations
    ]
