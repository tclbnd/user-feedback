# imapset — RFC 3501 IMAP 序列集与 `SEARCH` 复合查询求值引擎

纯 Python 3.9+ 标准库实现，遵循 RFC 3501 §6.4.4（SEARCH）、§6.4.8（UID）、§9（Formal Syntax，含 sequence-set 语义）。

## 运行入口

```bash
python3 -B imapset_check.py fixtures/basic_imap.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并返回退出码 `2`；全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。
- stdout 输出 JSON 数组，每个元素为 `{"file": "<文件名>", "name": "<用例名>", "valid": bool, "results": [...]|null, "error": null|"<错误信息>"}`。

## 模块导出

`imapset` 包导出：
- `ImapSetError(ValueError)`：序列集语法、SEARCH 语法、字面量、日期或消息 Schema 违规时抛出。
- `parse_sequence_set(expr)`：返回段列表，每项为 `[lo, hi]`（整数或 `"*"`；单值 `n` 为 `[n, n]`，两端均为整数时按升序规整）。
- `expand_sequence_set(expr, messages, uid_mode=False)`：返回升序去重的命中 `seq` 或 `uid` 列表。
- `parse_search_query(query)` / `evaluate_search(query, messages, uid_mode=False)`：解析 SEARCH 表达式并求值，返回升序命中 `seq` 或 `uid` 列表。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 消息 Schema

`messages` 为列表（可空），消息序号 `seq` 从 `1` 连续编号。每条消息含 `uid`（`1..4294967295` 严格整数，列表内严格递增）、`size`（非负严格整数）、`internal_date`（`YYYY-MM-DD`）、`flags`（可选字符串列表，默认 `[]`，大小写不敏感）、`headers`（可选 `{name: str|[str]}`，默认 `{}`，头名大小写不敏感）、`body`（可选，默认 `""`）。`uid_mode` 必须为严格 `bool`。

## SEARCH 支持范围

- 语法、词法与 `*` 的取值按 RFC 3501 §9 与 §6.4.4：支持双引号字符串与 `{n}` 字面量（按严格 UTF-8 解码），关键字大小写不敏感，相邻键隐式 AND，括号分组，前缀 `NOT` 与前缀二元 `OR`。
- 原子键：`ALL`、`SEEN`/`UNSEEN`、`FLAGGED`/`UNFLAGGED`、`ANSWERED`/`UNANSWERED`、`DELETED`/`UNDELETED`、`DRAFT`/`UNDRAFT`、`KEYWORD`/`UNKEYWORD <flag>`、`LARGER`/`SMALLER <n>`、`ON`/`BEFORE`/`SINCE <date>`（`DD-Mon-YYYY`，与 `internal_date` 比较）、`FROM`/`TO`/`SUBJECT <str>`、`HEADER <field> <str>`、`BODY`/`TEXT <str>`、`UID <sequence-set>` 以及裸序列集。
- 文本类匹配为 Unicode `casefold()` 后的子串匹配。

## 用例格式

顶层含非空字符串 `name` 与非空列表 `operations`：
- `{"op": "parse_set", "sequence_set": str}` -> `{"op": "parse_set", "ranges": [[lo, hi], ...]}`
- `{"op": "expand", "sequence_set": str, "messages": [...], "uid_mode": bool}`（`uid_mode` 可选，默认 `false`）-> `{"op": "expand", "matched": [int]}`
- `{"op": "search", "query": str, "messages": [...], "uid_mode": bool}`（`uid_mode` 可选，默认 `false`）-> `{"op": "search", "matched": [int]}`
