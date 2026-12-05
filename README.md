# ixdtf — RFC 9557 扩展日期时间解析与时区消歧

纯 Python 3.9+ 标准库实现（时区数据来自 `zoneinfo`），遵循 RFC 9557（IXDTF）与 RFC 3339。

## CLI 契约

```bash
python3 -B ixdtf_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema 时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。文本层面的拒绝只体现在单条结果的 `ok: false`。

## 输入 Schema

顶层含非空字符串 `name` 与非空列表 `operations`，每项为 `{"op": "parse", "text": str, "offset": str, "disambiguation": str}`：
- `offset`：`reject`（默认）、`use`、`prefer`、`ignore`，含义同 TC39 Temporal 的同名选项，决定文本中的数值偏移与时区注解不一致时如何取舍。
- `disambiguation`：`compatible`（默认）、`earlier`、`later`、`reject`，用于本地时间落在夏令时跳过或重叠区间时的取舍，含义同 Temporal。

## 文本格式

- 主体为 RFC 3339 `date-time`（偏移必填，小数秒 1–9 位，年份 `0001..9999`，秒为 `60` 时按 `59` 计），其后可跟 RFC 9557 后缀：至多一个时区注解（IANA 名称或 `±HH:MM`，只能位于第一个括号），以及任意个 `[key=value]` 标签；任一括号可带关键标志 `!`。
- IANA 名称区分大小写，须出现在 `zoneinfo.available_timezones()` 或等于 `UTC`。
- 已知标签只有 `u-ca`；其余标签按 RFC 9557 §3 的关键/非关键规则处理。`u-ca` 多次出现且取值不同时，按 RFC 9557 §3.3 判定冲突或取第一个值。
- `Z`、`-00:00` 与 `+00:00` 的语义差别按 RFC 9557 §2 处理；时区注解带 `!` 且与数值偏移不一致时，除 `ignore` 外一律拒收。

## 输出与错误码

- 成功：`{"op": "parse", "ok": true, "error_code": null, "input": str, "utc": str, "local_offset": str|null, "offset_known": bool, "time_zone": str|null, "calendar": str|null}`。
- `utc` 形如 `YYYY-MM-DDTHH:MM:SS[.f]Z`，小数部分去掉末尾的 0，全为 0 时省略；`local_offset` 为结果时刻在时区注解下的偏移，无注解时为文本偏移，偏移未知且无注解时为 `null`，格式 `±HH:MM`（有秒时追加 `:SS`）；`calendar` 无 `u-ca` 时为 `null`。
- 失败：`{"op": "parse", "ok": false, "error_code": str, "input": str}`，错误码按检查顺序：`SYNTAX`、`INVALID_DATE`、`UNKNOWN_CRITICAL`、`CALENDAR_CONFLICT`、`UNKNOWN_TIME_ZONE`、`OFFSET_MISMATCH`、`AMBIGUOUS_TIME`、`NONEXISTENT_TIME`。
