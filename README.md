# celexpr · CEL 表达式检查与求值

规则网关条件表达式引擎，语义以 cel-spec `doc/langdef.md`（语法、类型检查与重载、错误与逻辑运算、宏、相等与排序、溢出）为准，时间戳文本遵循 RFC 3339，时长文本采用 `1h30m5s` 形式。

## 命令行

```bash
python3 -B celexpr_check.py <case.json> [case2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组；无参数退出 `2`，全部文件合法退出 `0`，任一文件不可读、非 JSON 或结构无效退出 `1`。表达式自身出错不算文件无效。

## 输入

- 顶层只允许 `name`（非空字符串）、`exprs`（1 至 500 条字符串）、`decls`、`vars`；后两者可省略，键集合必须相同。
- `decls` 值为类型串：`int` `uint` `double` `bool` `string` `bytes` `null_type` `timestamp` `duration` `dyn`、`list(T)`、`map(K, V)`，其中 `K` 只能是 `string` 或 `dyn`。
- `vars` 按声明类型转换：`bytes` 为 base64，`timestamp`、`duration` 为上述文本；`dyn` 中 JSON 整数为 `int`、小数为 `double`。不匹配即无效。
- 内置函数：`size`、`int`、`uint`、`double`、`string`、`bytes`、`timestamp`、`duration`、`dyn`，以及宏 `has`、`all`、`exists`、`exists_one`、`map`、`filter`。

## 约定

- 每条表达式先解析，再按 `decls` 做静态类型检查，通过后才求值；检查不做任何隐式数值转换，`dyn` 推迟到运行时。
- 相等采用 langdef 的异构相等，运行时 `int`、`uint`、`double` 按数值比较；`timestamp` 限 0001 至 9999 年，`duration` 限 int64 纳秒。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`results`；无效时 `error` 非空、`results` 为 `null`。
- `results` 与 `exprs` 一一对应，项为 `{expr, type, result, error}`；`type` 为静态类型串（如 `list(int)`、`map(string, dyn)`），解析或检查失败时为 `null`。
- `result` 为 `{kind, value}` 或 `null`；`kind` 为运行时类型名（`list`、`map` 不带参数）。`value` 中 `bytes` 为 base64，`timestamp` 为 UTC 并以 `Z` 结尾，`duration` 为秒数加 `s`（如 `5405s`），两者小数取 0、3、6 或 9 位；非有限 `double` 为 `"Infinity"`、`"-Infinity"`、`"NaN"`，映射键转为字符串。
- `error` 与 `result` 互斥，取 `PARSE_ERROR`、`UNDECLARED_REFERENCE`、`NO_MATCHING_OVERLOAD`、`DIVISION_BY_ZERO`、`MODULUS_BY_ZERO`、`OVERFLOW`、`NO_SUCH_KEY`、`INDEX_OUT_OF_BOUNDS`、`INVALID_ARGUMENT`。
