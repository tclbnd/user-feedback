# thriftbin

用 Python 3.9+ 回放 Compact Protocol 裸 struct，仅标准库。

## 运行

`python3 -B thriftbin_check.py <fixture.json> [--json]`
两种调用均输出 JSON。退出码 0 成功，1 回放失败，2 用法错误。

## 输入

`op` 为 `encode`、`decode` 或 `compat_decode`。
前两种传 `schema`，兼容解码传 `reader_schema`。
编码传 `value` 对象，解码传 `hex` 字符串。
schema 是有序字段数组，每项含 `id`、`name`、`type`，
可加布尔 `required`（默认 false）及 `default`。
标量类型用名称。复合类型示例如下。
`{"type":"list","elem":"i32"}`（set 同形）
`{"type":"map","key":"string","value":"i32"}`
`{"type":"struct","fields":[]}`
binary 用十六进制，UUID 用标准字符串，集合用数组，
map 用键值对数组。非有限 double 用 NaN、Infinity、-Infinity 字符串。

## 输出

成功为 `{hex,error}` 或 `{value,error}`，error 为 null。
失败仅返回 error。错误码为 `INVALID_FIXTURE`、`INVALID_SCHEMA`、
`INVALID_VALUE`、`INVALID_WIRE`、`INVALID_UTF8`、`INTEGER_OVERFLOW`、
`TRUNCATED`、`TRAILING_BYTES`、`TYPE_MISMATCH`、`MISSING_REQUIRED`、
`UNKNOWN_FIELD`（普通解码）、`NESTING_LIMIT`。

`python3 -B -m unittest discover -s tests`

依据 [Apache Thrift Compact Protocol](https://github.com/apache/thrift/blob/master/doc/specs/thrift-compact-protocol.md)。
