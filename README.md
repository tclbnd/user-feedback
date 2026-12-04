# dkimcanon — RFC 6376 DKIM 签名头解析、头体规范化与体哈希校验器

纯 Python 3.9+ 标准库实现的 RFC 6376 DKIM（DomainKeys Identified Mail）规范化与签名基串构建引擎，支持 Tag-Value 签名头解析、`simple`/`relaxed` 头体规范化、多同名头选择与 `l=` 截断体摘要校验。

## CLI 契约

```bash
python3 -B dkimcanon_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）与非空 `operations` 列表，每项为 `parse_tag_list`、`canon_body` 或 `build_signing_input`：
  - `parse_tag_list`：`value`（DKIM-Signature 头值字符串）；
  - `canon_body`：`body`（字符串，行尾为 `\r\n`）、`algo`（`"simple"` | `"relaxed"`）、可选 `body_len`（非负严格整数或 `null`）；
  - `build_signing_input`：`headers`（`[{"name": str, "value": str}]`，按邮件自顶向下排列）、`dkim_header_name`（字符串，默认 `"DKIM-Signature"`）、`dkim_header_value`（字符串）、`body`（字符串）。

## RFC 6376 规范依据

- **Tag-Value 列表解析（RFC 6376 Sec. 3.2 & 3.5）**：解析 `;` 分隔的 `tag=value` 列表，忽略空白/折行（FWS），检测语法错误（`SYNTAX_ERROR`）与重复标签（`DUPLICATE_TAG`）；`build_signing_input` 同时校验必填标签 `v`（须为 `"1"`）、`a`（支持 `"rsa-sha256"` / `"ed25519-sha256"`）、`b`、`bh`、`d`、`h`、`s` 及 `c`（默认 `"simple/simple"`，可省略体算法默认 `"simple"`），缺失或不支持报 `INVALID_DKIM_HEADER`。
- **邮件体规范化与 `bh` 校验（RFC 6376 Sec. 3.4.3 / 3.4.4 / 3.7）**：严格遵循 `simple` 与 `relaxed` 邮件体规范化（含空体与尾随空行处理），支持 `l=` 字节截断（若 `l` 超出规范化体字节长度报 `BODY_LENGTH_EXCEEDED`），并计算 SHA-256 Base64 摘要与头中 `bh=` 比对。
- **邮件头选择与签名基串构建（RFC 6376 Sec. 3.4.1 / 3.4.2 / 3.7 / 5.4.2）**：按 `h=` 头名顺序执行 RFC 6376 同名头选择与头规范化，末尾附加剥离 `b=` 值后的 DKIM 头形成完整待签字节串（UTF-8 编码并输出 SHA-256 hex 摘要与规范化文本）。

## 输出契约

- `parse_tag_list`：`{"op": "parse_tag_list", "ok": bool, "error_code": str|null, "tags": dict|null}`
- `canon_body`：`{"op": "canon_body", "ok": bool, "error_code": str|null, "canonical_body": str|null, "body_hash_b64": str|null}`
- `build_signing_input`：`{"op": "build_signing_input", "ok": bool, "error_code": str|null, "header_algo": str|null, "body_algo": str|null, "body_hash_b64": str|null, "body_hash_match": bool|null, "signing_input": str|null, "signing_sha256_hex": str|null}`
