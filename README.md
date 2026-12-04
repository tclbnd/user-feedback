# zonecheck — DNS 主区域文件解析与故障诊断引擎

纯 Python 3.9+ 标准库实现的 RFC 1035 / RFC 1034 / RFC 2181 / RFC 4592 DNS 主区域文件（Master File）解析与区域一致性诊断工具。

## CLI 契约

```bash
python3 -B zonecheck_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 任意输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {"op": "parse", "origin": "example.com.", "default_ttl": 300, "zone_text": "..."},
    {"op": "audit", "origin": "example.com.", "default_ttl": 300, "zone_text": "..."}
  ]
}
```

- `name` 为非空字符串，`operations` 为非空列表。
- `origin` 必填非空字符串（规范化后须为合法绝对域名，如 `example.com.` 或 `.`）；`default_ttl` 可选，为非负严格整数（拒绝 `bool`）或 `null`；`zone_text` 必填字符串。

## 解析规范（`op: "parse"`）

依据 RFC 1035 §5 主区域文件语法：
- 支持 `$ORIGIN <domain>`（相对域名基于当前 `$ORIGIN` 展开）与 `$TTL <duration>` 指令；
- 支持圆括号 `(...)` 跨行分组与 `;` 行尾注释（双引号字符串内的特殊字符按字面处理）；
- 资源记录首字段为空白时继承上一条记录的 owner name；支持 `[ttl] [class]` 与 `[class] [ttl]` 两种顺序（默认 class `IN`），TTL 支持非负整数或 `w/d/h/m/s` 组合（如 `1d12h`，上限 `2147483647`）；若无显式 TTL 且无当前 `$TTL`（含初始 `default_ttl`），判为解析错误 `MISSING_TTL`；
- 域名解析支持 `@`、相对名补全当前 `$ORIGIN`、反斜杠转义（`\X` 与 `\DDD` 三位十进制字节），规范化输出小写 FQDN（末尾含 `.`），并校验标签长度 `1..63` 字节与完整域名编码长度 `<= 255` 字节；
- 支持记录类型：`SOA`、`NS`、`A`、`AAAA`、`CNAME`、`MX`、`TXT`、`PTR`、`SRV`、`RRSIG`、`NSEC`、`NSEC3`；对 `A`/`AAAA` 校验 IPv4/IPv6 地址合法性并输出标准格式，`TXT` 支持多段引号拼接且单段编码长度不得超过 `255` 字节；
- 解析返回：`{"op": "parse", "ok": bool, "error_code": str|None, "origin": str, "records": [{"owner": str, "ttl": int, "rclass": str, "rtype": str, "rdata": dict, "line": int}]}`。

## 诊断规范（`op: "audit"`）

先执行 `parse`；若解析失败，返回 `{"op": "audit", "ok": false, "error_code": <parse_error_code>, "record_count": 0, "issue_count": 0, "issues": []}`。解析成功后依据 RFC 1034、RFC 2181、RFC 4592 与 RFC 7505 诊断以下问题：

- `SOA_COUNT_ERROR`：区域 apex（初始 `origin`）缺少 `SOA` 或存在多条 `SOA`，或非 apex 节点出现 `SOA`；
- `OUT_OF_ZONE_OWNER`：记录 owner 不属于区域 apex 及其子域；
- `WILDCARD_INVALID`：owner 包含非法通配符位置或形式（仅允许最左单标签 `*`）；
- `CNAME_COEXISTENCE`：存在 `CNAME` 的 owner 同时存在其他记录（多条 `CNAME` 亦违规；允许与 DNSSEC 元记录 `RRSIG`/`NSEC`/`NSEC3` 共存）；
- `CNAME_LOOP`：区内 `CNAME` 指向形成环路（含自环）；
- `CNAME_CHAIN`：区内非环路 `CNAME` 指向另一条区内 `CNAME`；
- `CNAME_TARGET_VIOLATION`：`NS`、`MX` 或 `SRV` 目标域名指向区内 `CNAME`（Null MX `0 .` 与 Null SRV `0 0 0 .` 豁免）；
- `TTL_MISMATCH`：同一 `(owner, rclass, rtype)` RRset 内记录的 TTL 不一致（每个违规 RRset 报告 1 条）；
- `DUPLICATE_RR`：同一 `(owner, rclass, rtype)` 下存在语义等价的重复 `rdata`（域名类字段大小写无关，`TXT` 字节精确匹配）；
- `DANGLING_NS_GLUE`：非 apex 子域委派的 `NS` 目标位于该被委派子域内（in-bailiwick），但区域内缺少该目标的 `A` 或 `AAAA` glue 记录。

每条诊断项格式：`{"code": str, "owner": str, "rtype": str, "target": str|None}`，结果按 `(code, owner, rtype, target or "")` 升序去重排列。
返回：`{"op": "audit", "ok": issue_count == 0, "error_code": None, "record_count": int, "issue_count": int, "issues": [...]}`。
