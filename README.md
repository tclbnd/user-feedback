# cfgmask — LLM 受限解码 CFG Earley 增量前缀与词表掩码引擎

纯 Python 3.9+ 标准库实现的上下文无关文法（CFG）静态诊断器与 LLM 受限解码（Constrained Decoding）词表 Token 合法性掩码计算引擎。

## CLI 契约

```bash
python3 -B cfgmask_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {
      "op": "audit_grammar",
      "start": "S",
      "rules": {
        "S": [[{"nt": "S"}, {"lit": "+"}, {"nt": "D"}], [{"nt": "D"}]],
        "D": [[{"charset": "0-9"}]]
      }
    },
    {
      "op": "mask",
      "start": "S",
      "rules": {"S": [[{"charset": "0-9"}, {"nt": "S"}], []]},
      "prefix": "12",
      "vocab": [
        {"id": 0, "text": "<EOS>", "is_eos": true},
        {"id": 1, "text": "34"},
        {"id": 2, "text": "3a"}
      ]
    }
  ]
}
```

- `start` 为非空字符串；`rules` 为非空映射 `{nonterminal: [production, ...]}`，每条产生式为符号列表（空列表 `[]` 表示空产生式 $\varepsilon$），符号支持：
  - `{"nt": str}`：非终结符引用；
  - `{"lit": str}`：非空字面字符串终结符（按字符序列逐字匹配）；
  - `{"charset": str}`：单字符类匹配（支持 `a-z` 区间、首字符 `^` 取反与 `\` 转义）。
- `mask`：`prefix` 为字符串；`vocab` 为非空列表，每项含唯一非负严格整数 `id`、字符串 `text` 与可选布尔 `is_eos`（默认 `false`）。

## 文法审计规范（`op: "audit_grammar"`）

- 检测并返回所有静态文法问题（按 `(code, symbol)` 去重升序）：
  - `UNDEFINED_START`：`start` 不在 `rules` 中；
  - `UNDEFINED_NONTERMINAL`：产生式引用了未在 `rules` 中定义的非终结符；
  - `UNREACHABLE_NONTERMINAL`：从 `start` 出发无法到达的已定义非终结符；
  - `UNPRODUCTIVE_NONTERMINAL`：无法推导出任何有限终结符串的已定义非终结符（如无终止基例的循环规则）；
  - `EMPTY_LANGUAGE`：`start` 不可推导出任何有限终结符串。
- 输出 `nullable`（可推导出空串 $\varepsilon$ 的所有已定义非终结符升序列表）与 `issues`。

## 受限解码掩码规范（`op: "mask"`）

- 支持任意左递归、右递归、歧义文法及可空产生式 $\varepsilon$；
- **可终结前缀剪枝**：仅保留能推导出至少一条有限终结串的规则与符号参与前缀匹配（消除进入无解死胡同分支的假合法前缀）；
- 判断当前 `prefix` 是否为该文法语言的有效前缀（`prefix_valid`）及完整合法串（`prefix_complete`）；
- 对 `vocab` 中每个 token 计算合法性（按 `id` 升序返回 `allowed_ids` 与 `blocked_ids`）：
  - `is_eos: true`：当且仅当 `prefix_complete` 为 `true` 时允许；
  - 普通 token：当且仅当 `prefix + text` 仍属于该文法语言的有效前缀（即存在有限后缀使整串被文法接受）时允许。

## 输出契约

- `audit_grammar`：`{"op": "audit_grammar", "ok": issue_count == 0, "nullable": [str], "issue_count": int, "issues": [{"code": str, "symbol": str}]}`
- `mask`：`{"op": "mask", "prefix_valid": bool, "prefix_complete": bool, "allowed_ids": [int], "blocked_ids": [int]}`
