# roaringx

Python 3.9+，仅用标准库。
`python3 -B roaringx_check.py [--json] fixture.json`

## 夹具

- `left` 默认空，`right` 为集合运算右侧。
- 集合可写成整数数组，或对象 `{values, ranges, run_optimize}`。
- 对象也可用 `hex` 代替 `values`，先读标准 Roaring 32 位便携流。
- 写入 `values` 或读流后，依次应用 `ranges`，最后按布尔开关优化。
- `range_add(lo, hi)` 使用半开区间 `[lo, hi)`，区间端点允许 `2^32`。
- `op` 默认 `inspect`，也可取 `AND/OR/XOR/ANDNOT`。
- `rank` 和 `select` 均为查询数组，缺省为空。

## 输出

- JSON 含 `cardinality` 与按高位升序的 `containers`。
- 容器字段为 `key/type/cardinality/bytes`，类型为 `array/bitmap/run`。
- `bytes` 仅计容器载荷；`hex` 为规范便携流的小写十六进制。
- `hex` 仅在存在行程容器时使用带行程标记的头。
- 运算遇到行程容器才继续比较是否值得以行程保存结果。
- `rank` 计小于等于查询值的元素数；`select` 从 0 开始。
- 元素及 rank 查询为 `0..2^32-1` 内的整数。

## 状态

退出 0 表示成功，退出 1 输出 `{"error":"CODE"}`，退出 2 表示用法错误。
`INVALID_FIXTURE / INVALID_INTEGER / INVALID_RANGE / INDEX_RANGE / INVALID_HEX`
`BAD_COOKIE / BAD_HEADER / BAD_OFFSET / BAD_CONTAINER / TRUNCATED / TRAILING_DATA`

测试 `python3 -B -m unittest discover -s tests`。
参考 [Roaring 便携格式](https://github.com/RoaringBitmap/RoaringFormatSpec)。
