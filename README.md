# bsonwire · BSON 文档编解码与校验

依据 BSON 1.1（bsonspec.org），整数与长度均为小端，纯标准库实现。

## 命令行

```bash
python3 -B bsonwire_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数退出 `2`，全部文件合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`；单个用例编解码失败不算文件错误。

## 输入

- 顶层 `{name, options, cases}`：`name` 非空，`cases` 非空。
- `options` 可省：`strict` 为布尔，默认 `false`；`max_depth` 为 1–100 的整数，默认 `32`，顶层文档深度为 1。
- 用例 `{id, op, ...}`：`id` 非空且不重复；`op` 为 `encode` 时带 `value`（须为文档），为 `decode` 时带偶数长度的 `hex`。

## 值映射

- 对象为 document，数组为 array，另有 string、boolean、null；键名按 cstring 编码。
- 整数取能容纳的最短类型 int32 或 int64；浮点为 double，只接受有限值。
- 仅含下列一个键的对象为专用类型：`{"$binary": {"subtype", "hex"}}`、`{"$oid": 24 位小写十六进制}`、`{"$date": 纪元毫秒}`、`{"$timestamp": {"t", "i"}}`、`{"$regex": {"pattern", "options"}}`。
- `$date` 为有符号 64 位，`t`、`i` 为无符号 32 位；binary 子类型取 `0x00–0x09` 或 `0x80–0xFF`；regex 两个字段均为 cstring，选项字符取 `ilmsux`。
- 编码输出小写 `hex`。解码输出同一映射，binary 的 `hex` 为数据本身，regex 选项按字母序去重。
- 其余元素类型不支持。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, results}`，无效时 `results` 为 `null`。
- `results[i]` 为 `{id, ok: true, hex}`、`{id, ok: true, value}` 或 `{id, ok: false, error}`。
- `error` 取 `INVALID_VALUE`、`INVALID_DOUBLE`、`INVALID_STRING`、`INVALID_CSTRING`、`INVALID_BOOL`、`INVALID_BINARY`、`INVALID_OBJECTID`、`INVALID_REGEX`、`INVALID_ARRAY_KEYS`、`INT_OVERFLOW`、`DUPLICATE_KEY`、`UNKNOWN_TYPE`、`TRUNCATED_INPUT`、`TRAILING_BYTES`、`LENGTH_MISMATCH`、`MAX_DEPTH_EXCEEDED`。
- `strict` 时另查同层重复键和未按字母序去重的 regex 选项，否则同名键以后出现者为准。
- 输入字节少于顶层声明长度报 `TRUNCATED_INPUT`，多于报 `TRAILING_BYTES`，其余长度或结尾不符报 `LENGTH_MISMATCH`。
