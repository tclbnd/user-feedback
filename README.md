# hclparse · 应用配置解析

## CLI

```bash
python3 -B hclparse_check.py <input.json> [input.json ...]
```

读取 UTF-8，按参数顺序输出 JSON 数组。无参数退出 `2`。
文件不可读、JSON 或输入结构无效时退出 `1`，其余退出 `0`。
单个 `source` 失败只记在该项，继续处理其余项和文件。

## 输入 Schema

- 顶层字段 `name`、`cases` 必填，`vars` 选填，拒绝额外字段。
- `name` 是非空字符串。`cases` 是非空数组，顺序保留。
- 每项仅含 `id`、`source` 与可选 `vars`。`id` 非空且在文件内唯一，`source` 是字符串。
- `vars` 为对象或 `null`，缺省等同空对象。项内变量逐键覆盖文件级变量。
- `var` 访问合并的变量，`local` 访问各顶层 `locals` 块的属性。

## 输出 Schema

- 每个文件报告为 `{file, name, valid, error, results}`，`file` 是文件名。
- 有效文件的 `error` 为 `null`。无效时 `results` 为 `null`，`error` 为非空诊断字符串。
- 无效报告沿用可读的字符串 `name`，缺失时使用文件名去掉最后一个扩展名。
- 成功项为 `{id, ok: true, value}`，`value` 为 `{attributes, blocks}`。
- `attributes` 是属性名到 JSON 值的映射。`blocks` 是源顺序数组，每项为 `{type, labels, attributes, blocks}`，`labels` 是字符串数组。
- 失败项为 `{id, ok: false, error}`，`error` 取下列错误码。

## 错误码

`SYNTAX_ERROR`、`DUPLICATE_ATTRIBUTE`、`BLOCK_ATTR_CONFLICT`、`DUPLICATE_KEY`、
`UNDEFINED_VARIABLE`、`CIRCULAR_REFERENCE`、`TYPE_MISMATCH`、`INVALID_INDEX`、`DIVIDE_BY_ZERO`。

## 语法依据

[HCL2 Native Syntax](https://github.com/hashicorp/hcl/blob/main/hclsyntax/spec.md) 的结构、字面量、集合构造、访问、运算和条件表达式，以及引号与 heredoc 模板。本接口覆盖模板插值与 `if`、`for` 指令。
