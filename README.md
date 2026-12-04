# tarhdr — POSIX.1-1988 USTAR / POSIX.1-2001 PAX 归档头解析与安全审计器

纯 Python 3.9+ 标准库实现的 TAR 归档解析与安全审计引擎，遵循 POSIX.1-1988 USTAR 与 POSIX.1-2001 PAX 归档格式规范。

## CLI 契约

```bash
python3 -B tarhdr_check.py <input1.json> [input2.json ...]
```

- 无参数退出码 `2`；每个输入 JSON 对应输出列表中的 `{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件缺失时该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

顶层含非空字符串 `name` 与非空 `operations` 列表，每项为：
- `{"op": "inspect_archive", "hex": str, "allow_signed_checksum": bool}`（`allow_signed_checksum` 可选默认 `false`）。

## 归档与安全规范（POSIX.1-1988 USTAR / POSIX.1-2001 PAX）

- **块与校验和**：512 字节定长块；遵循 USTAR 校验和（8 字节空格占位，可选历史有符号兼容）、八进制与 GNU base-256 数值解析及 `prefix`/`name` 路径拼接。
- **PAX 扩展头**：解析 `x`（单条目作用域）与 `g`（全局作用域）长度前缀扩展记录（覆盖 `path`、`linkpath`、`size`、`uid`、`gid`），扩展头自身不计入 `entries`，记录实际覆盖键至 `pax_keys`（升序）。
- **错误码与诊断码**：
  - 致命 `error_code`：`INVALID_HEX`、`UNALIGNED_ARCHIVE`、`TRUNCATED_ARCHIVE`、`BAD_CHECKSUM`、`INVALID_NUMBER`、`INVALID_PAX`。
  - 非致命 `diagnostics`（去重升序）：`ABSOLUTE_PATH`、`PATH_TRAVERSAL`、`LINK_ESCAPE`、`DUPLICATE_PATH`、`MISSING_EOF_BLOCKS`。

## 输出契约

- `{"op": "inspect_archive", "ok": bool, "error_code": str|None, "entries": [{"path": str, "type": str, "size": int, "linkpath": str|None, "uid": int, "gid": int, "pax_keys": [str]}], "diagnostics": [str]}`（`type` 取 `"file"|"dir"|"symlink"|"hardlink"|"other"`）。
