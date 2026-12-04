# spdxlic — SPDX v2.3 开源许可证表达式解析与合规求解引擎

纯 Python 3.9+ 标准库实现的 SPDX License Expression v2.3 词法/语法解析、规范化化简与企业合规策略可满足性求解工具。

## CLI 契约

```bash
python3 -B spdxlic_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "known_licenses": ["MIT", "Apache-2.0", "BSD-3-Clause", "GPL-2.0-only", "GPL-3.0-only", "LGPL-2.1-or-later", "ISC", "MPL-2.0"],
  "known_exceptions": ["Classpath-exception-2.0", "LLVM-exception", "GCC-exception-3.1"],
  "operations": [
    {"op": "normalize", "expr": "(mit or Apache-2.0) and MIT"},
    {"op": "evaluate", "expr": "(GPL-3.0-only OR MIT) AND Apache-2.0", "allowed": null, "denied": ["GPL-3.0-only"]}
  ]
}
```

- `name` 为非空字符串，`operations` 为非空列表；`known_licenses` / `known_exceptions` 可选（不提供时使用上述默认内置清单，须为非空字符串列表）。
- `normalize`：`expr` 为字符串。
- `evaluate`：`expr` 为字符串，`allowed`（可选 `null` 或字符串列表）与 `denied`（可选 `null` 或字符串列表）。

## SPDX v2.3 语法与规范化规则

- **优先级（高到低）**：`+` > `WITH` > `AND` > `OR`；支持括号 `(...)` 改变优先级。
- **操作符与标识**：
  - `AND`/`OR`/`WITH` 大小写无关（规范化统一为大写）；
  - 标准 License ID 与 Exception ID 匹配时大小写无关（规范化还原为 `known_licenses`/`known_exceptions` 中的标准大小写），未知标准 ID 报 `UNKNOWN_LICENSE`，未知例外报 `UNKNOWN_EXCEPTION`；
  - `+` 仅可无空格紧跟标准 License ID（不可用于 `LicenseRef-`、括号表达式、重复 `++` 或前有空格）；
  - `WITH` 左侧须为原子许可（标准 `ID`、`ID+` 或 `LicenseRef`），禁止复合括号表达式如 `(A OR B) WITH Exc`，右侧须为合法 Exception ID；
  - `LicenseRef-<id>` 与 `DocumentRef-<doc>:LicenseRef-<id>`（`<doc>`/`<id>` 仅含 `[A-Za-z0-9.-]+`）保留原始大小写且免于 `known_licenses` 检查。
- **规范化（`op: "normalize"`）**：
  - 扁平化同级 `AND`/`OR` 并去重、按规范化字符串字典序升序排列子项；
  - 仅在 `OR` 作为 `AND` 直接子节点时保留外层括号，消除所有冗余括号。

## 合规可满足性求解（`op: "evaluate"`）

先解析校验表达式；解析失败返回 `ok: false, error_code`。否则：
- 每个原子项（如 `MIT`、`GPL-2.0-only+`、`GPL-2.0-only WITH Classpath-exception-2.0`、`LicenseRef-custom`）的合规判定规则：
  - 将策略清单 `allowed`/`denied` 中标准 ID/例外归一化至标准大小写；
  - 对带 `WITH` 的原子项 `base WITH exc`：若完整串 `base WITH exc` 显式出现在 `denied` 则拒绝，若显式出现在 `allowed`（且未在 `denied`）则豁免放行；否则回退按 `base` 判定；
  - 通用规则：先检查 `denied`（命中则拒），若 `allowed` 非空则须命中 `allowed` 方可放行（`allowed` 为 `null` 表示黑名单模式，未命中 `denied` 即放行）。
- 表达式存在至少一个全部由合规原子项构成的满足赋值时，`compliant: true`，并在所有可行选择集合中选出**基数最小**、平局按排序后列表字典序最小的最优集合 `chosen`；否则 `compliant: false`，`chosen: []`，并返回表达式中所有不合规原子项的去重升序列表 `blocking`。

## 输出契约

- `normalize`：`{"op": "normalize", "ok": bool, "error_code": str|None, "canonical": str|None}`
- `evaluate`：`{"op": "evaluate", "ok": bool, "error_code": str|None, "compliant": bool, "chosen": [str], "blocking": [str]}`
