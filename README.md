# jsonfix — LLM 破损 JSON 输出流式修复与诊断引擎

纯 Python 3.9+ 标准库实现的大模型结构化输出 JSON 修复引擎，支持 Markdown 代码围栏与前后散文剥离、词法级注释清理、单引号/无引号键与裸换行修复、Python/JS 非标准字面量归一化、缺失/尾逗号容错及流式截断自动闭合。

## CLI 契约

```bash
python3 -B jsonfix_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {"op": "repair", "raw": "```json\n{'a': True, // note\n b: [1, 2,]}\n```"}
  ]
}
```

- `operations` 为非空列表，每项为 `{"op": "repair", "raw": str}`。

## JSON 修复规范

- **严格合法输入**：若 `raw.strip()` 本身已是合法 RFC 8259 JSON（不含 `NaN`/`Infinity`），直接解析并返回 `repairs: []`。
- **围栏与散文提取**：
  - 若存在 Markdown 围栏块（` ```[a-zA-Z0-9_-]*\n ... ``` `，允许末尾缺少闭合 ` ``` `），提取首个围栏块内容并记录 `STRIPPED_FENCE`；
  - 若首非空字符不是 `{`/`[`/引号/数字/`-`/`+`/`.`/合法字面量，向前定位首个 `{` 或 `[` 起算并记录 `STRIPPED_PROSE`；若全程找不到可解析起点返回 `ok: false, error_code: "UNREPAIRABLE"`。
- **注释清理（绝不破坏字符串内部内容）**：剔除行注释 `//...`、`#...` 与块注释 `/* ... */`（未闭合块注释至 EOF），记录 `STRIPPED_COMMENT`。
- **字符串与对象键修复**：
  - 单引号字符串（记录 `SINGLE_QUOTED_STRING`），支持 `\'` 反转义并安全保留内部 `"`；
  - 字符串内裸 `\n`/`\r`/`\t` 按对应控制字符解析（记录 `UNESCAPED_CONTROL_CHAR`）；非标准转义 `\c`（不属于 `\" \\ \/ \b \f \n \r \t \uXXXX`）解码为字面 `c`（记录 `INVALID_ESCAPE`）；未闭合字符串至 EOF 自动闭合（记录 `AUTO_CLOSED_STRING`）；
  - 对象键允许无引号标识符 `[A-Za-z_$][A-Za-z0-9_$-]*`（记录 `UNQUOTED_KEY`）。
- **字面量与数字**：
  - 独立 token `True`/`False`/`None`/`undefined` 分别转为 `true`/`false`/`null`（记录 `NONSTANDARD_LITERAL`）；
  - `NaN`/`Infinity`/`-Infinity` 转为 `null`（记录 `NON_FINITE_NUMBER`）；
  - 允许 `+42`、`.5`、`5.` 与截断指数如 `1.2e+`（还原为 `1.2`），记录 `NONSTANDARD_NUMBER`。
- **结构与截断闭合**：
  - 容错尾逗号（`TRAILING_COMMA`）与元素/成员间缺失逗号（`MISSING_COMMA`）；
  - 流式截断自动补齐未闭合的 `}` / `]`（`AUTO_CLOSED_CONTAINER`）；对象截断于键后缺值处（如 `{"a": 1, "b"` 或 `{"a": 1, "b":`）自动补 `null` 并记录 `AUTO_FILLED_NULL`；
  - 顶层合法值后残留非注释废话时忽略尾部并记录 `TRAILING_TEXT`。

## 输出契约

每个操作返回：
`{"op": "repair", "ok": bool, "error_code": str|null, "value": any, "canonical_json": str|null, "repairs": [str]}`（`canonical_json` 为 `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`；`repairs` 去重并按字典序升序）。
