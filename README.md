# citecheck — RAG 生成文本引用溯源、证据支撑核验与连续重编号引擎

纯 Python 3.9+ 标准库实现，引用格式遵循 IEEE 数字引用风格，代码区域识别遵循 CommonMark 0.31 围栏代码块与行内代码规则，文本规范化使用 Unicode NFKC（UAX #15）。

## 运行入口

```bash
python3 -B citecheck_check.py fixtures/basic_cite.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并返回退出码 `2`；全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。
- stdout 输出 JSON 数组，每个元素为 `{"file": "<文件名>", "name": "<用例名>", "valid": bool, "results": [...]|null, "error": null|"<错误信息>"}`。

## 模块导出

`citecheck` 包导出 `CiteSchemaError(ValueError)`（来源列表、回答文本或阈值 Schema 违规时抛出）、`audit_citations(answer, sources, min_support=0.4)` 与 `evaluate_case(payload)`。

## 输入 Schema

- `sources`：列表（可空），第 `k` 项对应引用号 `[k]`（1-based），每项含非空唯一字符串 `id` 与字符串 `text`。
- `answer`：字符串；`min_support`：`(0, 1]` 内有限数值（拒绝 `bool`），默认 `0.4`。

## 核验规则

- 引用标记为正文中仅含数字、逗号、连字符与空白的方括号，如 `[1]`、`[1, 3-5]`；代码区域内的方括号不是引用。编号为 `0`、带前导零、空项或反向区间记为畸形，超出来源数记为越界。
- 声明句按换行与中英文句末标点（`.!?。！？`）切分，小数、版本号与常见英文缩写（`Dr.`、`Mr.`、`Mrs.`、`Ms.`、`Prof.`、`Inc.`、`Ltd.`、`e.g.`、`i.e.`、`etc.`、`vs.`）不断句，句末标点后紧邻的引用归属前一句。
- 内容词元：NFKC 并小写后的 `[a-z0-9]+` 词（剔除停用词 `the a an is are was were be to of and in on for with by as at it this that`）与每个 CJK 汉字（`一-鿿`）。没有内容词元的句子不计入 `claims`。
- `support` 为句子词元被所引来源合并词元覆盖的比例，保留 `4` 位小数；`support >= min_support` 且无畸形、越界引用时 `grounded: true`。
- 问题码：`MISSING_CITATION`、`UNSUPPORTED_CLAIM`、`MALFORMED_CITATION`、`OUT_OF_RANGE`。
- 全文无畸形与越界引用时，按来源首次被引用的顺序重编号为 `1..k`，同一位置相邻的引用组合并为单个升序 `[n1, n2, ...]`，代码区域保持原样；否则 `renumbered_answer` 为 `null`。

## 输出与用例格式

`audit_citations` 返回：

```json
{"op": "audit", "all_grounded": bool, "out_of_range": [int], "malformed_citations": [str],
 "used_source_ids": [str], "renumbered_answer": str|null,
 "claims": [{"text": str, "cited": [int], "support": float, "grounded": bool, "issues": [str]}]}
```

`cited` 为句内合法来源编号升序去重，`issues` 按字母序；`all_grounded` 要求全文无畸形与越界引用且全部句子 `grounded`。`out_of_range` 升序去重，`malformed_citations` 按出现顺序记录原文，`used_source_ids` 按首次引用顺序列出合法来源 `id`。顶层含非空字符串 `name` 与非空列表 `operations`，每项 `{"op": "audit", "answer": str, "sources": [...], "min_support": float}`（`min_support` 可选）。
