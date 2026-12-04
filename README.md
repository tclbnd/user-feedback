# vcard4 — RFC 6350 / RFC 6868 vCard 4.0 解析与规范化序列化引擎

纯 Python 3.9+ 标准库实现的 vCard 4.0（RFC 6350 + RFC 6868）多卡片解析、结构化字段解码、`PREF` 优先级提取与 75 字节 UTF-8 安全折行序列化工具。

## CLI 契约

```bash
python3 -B vcard4_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {"op": "parse", "text": "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Alice\r\nEND:VCARD\r\n"},
    {"op": "canonicalize", "text": "..."}
  ]
}
```

- `name` 为非空字符串，`operations` 为非空列表。
- 每个操作 `op` 为 `"parse"` 或 `"canonicalize"`，`text` 为字符串。

## RFC 6350 / RFC 6868 规范

- **折行展开（Unfolding）**：统一识别 `\r\n` 或 `\n` 后紧跟单个空格或水平制表符 `\t` 为续行，仅剥离换行符与该首个空白字符（保留其后的额外空白）。
- **卡片边界与必选校验**：支持单文本包含多张卡片（忽略卡片外空行）；每张卡片须以 `BEGIN:VCARD` 起、`END:VCARD` 止（禁止嵌套或未闭合），包含恰好 1 条 `VERSION:4.0`（非 `4.0` 报 `UNSUPPORTED_VERSION`）且至少 1 条非空 `FN`（缺失报 `MISSING_FN`）。
- **属性行词法 `[group.]NAME*(;PARAM=VAL):VALUE`**：
  - 组名归一化小写，属性名与参数名归一化大写；
  - 双引号参数值内可包含 `:`、`;`、`,` 而不触发分隔；解析参数值须遵循 RFC 6868（`^n`→`\n`、`^^`→`^`、`^'`→`"`，其余 `^x` 保持字面）；
  - 未加引号的参数值按 `,` 拆分为多值列表，双引号包裹的值视为单个参数值；同名参数重复出现时合并其值列表；
  - `PREF` 参数若存在须为 `1..100` 整数（否则报 `INVALID_PREF`）。
- **属性值解析**：
  - 结构化属性 `N`（固定 5 段）与 `ADR`（固定 7 段）：先按未转义 `;` 分段，每段内再按未转义 `,` 拆子项，最后反转义（`\n`/`\N`→`\n`、`\,`→`,`、`\;`→`;`、`\\`→`\`），不足段数补 `[]`；
  - 多值列表属性 `CATEGORIES`、`NICKNAME`：按未转义 `,` 拆分再反转义；
  - 其他标量属性（含 `FN`、`EMAIL`、`TEL`、`ORG`、`NOTE` 等）：直接反转义为字符串。
- **规范化序列化（`op: "canonicalize"`）**：
  - 先解析校验；解析失败返回 `ok: false, error_code`；
  - 每张卡片输出 `BEGIN:VCARD`、`VERSION:4.0`、随后将其余属性按 `(name, pref_rank, group or "", index)` 稳定排序（无 `PREF` 时 `pref_rank = 101`）、末尾 `END:VCARD`；参数按参数名升序输出，含 `,`/`;`/`:` 的参数值加双引号并执行 RFC 6868 转义；
  - 每行按 RFC 6350 §3.2 以 `\r\n` 换行并折行至**不超过 75 UTF-8 字节**（续行以单个空格起始，严禁在多字节 UTF-8 字符中间截断）。

## 输出契约

- `parse`：`{"op": "parse", "ok": bool, "error_code": str|None, "cards": [{"version": "4.0", "fn": str, "properties": [{"group": str|None, "name": str, "params": dict, "pref": int|None, "value": ...}]}]}`（`fn` 取 `PREF` 最高、平局取先出现的 `FN` 标量值）。
- `canonicalize`：`{"op": "canonicalize", "ok": bool, "error_code": str|None, "text": str|None, "card_count": int}`。
