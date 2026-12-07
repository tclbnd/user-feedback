# grapheme

`python3 grapheme_check.py [--json] <fixture.json>`
Python 3.9+，仅标准库。读取 UTF-8 JSON，输出一行 JSON。
成功退出 0，夹具或业务错误 1，用法错误 2。

## 输入

根对象的 `text` 为原文，`operations` 按请求顺序排列。
操作形如 `{"op":"count"}`，支持 `split`、`count`、`slice`、`truncate`。
采用 Unicode 15.1.0 UAX #29 默认扩展字素簇，属性表位于 `fixtures/unicode15_1.json`。
`slice` 接收整数 `start`、`end`，缺省或 null 表示开放端点。
切片用 Python 的半开区间、负索引及越界裁剪语义。
`truncate` 至少提供 `max_clusters`、`max_bytes` 中的一个。
预算须为非负整数，null 表示该项无限制。
`ellipsis` 是可选字符串，缺省为空串。
原文超预算时先为完整省略号预留预算，再取能容纳的最长整簇前缀。
省略号自身超预算时省略它。原文能全保留时直接返回原文。

## 输出

`results` 与操作逐项对应，每项保留 `op`。
`split` 的 `clusters` 每项含 `text`、`cp_start`、`cp_end`、`byte_start`、`byte_end`。
两种坐标均从零起、右端不包含。字节坐标使用原文的 UTF-8 编码。
`count` 返回 `count`，切片与截断返回 `text`，截断另有布尔值 `truncated`。
所有操作保留原始码点，不做正规化。

失败输出 `{"error":{"code":"BAD_FIXTURE"}}` 的结构。
错误码另有 `INVALID_TEXT`、`INVALID_OP`、`INVALID_INDEX`、`INVALID_BUDGET`、`SURROGATE`。
`SURROGATE` 表示文本或省略号含代理码点。
