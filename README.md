# hllsketch

`python3 hllsketch_check.py [--json] <fixture.json>`
Python 3.9+ 标准库，UTF-8 JSON 输入，单行 JSON 输出。
成功退出 0，数据错误退出 1，用法错误退出 2。

## 输入

`sketches` 为名称到配置的映射，`ops` 为操作数组，缺省皆为空。
名称为非空字符串。配置 `p` 为 4–16 的整数，默认 12。
`sparse_threshold` 为 0–2^p 的整数，默认 2^p/4。
`add` 用 `name` 指定草图，接收 `items` 字符串数组和
`hashes` 预哈希数组，两者可并用，缺省为空。
预哈希为恰好 16 位十六进制字符的字符串。
文本按 UTF-8 取 SHA-256 前 8 字节作 64 位大端哈希，保证逐位确定。
`merge` 将 `source` 合入 `name`，`stats` 查询 `name`。
`intersection` 查询非空 `names` 数组，重复名称视作同一草图。
每个操作对象以 `op` 指定上述类型。

## 输出

`results` 顺序记录各次 stats 与 intersection，交集行只有 `estimate`。
`sketches` 报告所有草图的最终统计，交集估计下限为零。
统计字段为 `mode`（sparse / dense）、`occupied`、`estimate`、
`rse`（相对标准误）和累计 `promotions`，浮点按 binary64 输出。
算法依据 Flajolet 等（2007）和 Heule、Nunkesser、Hall（EDBT 2013）。

错误为 `{"error":{"code":"BAD_FIXTURE"}}` 形式。
配置错误为 `INVALID_PRECISION`、`INVALID_THRESHOLD`。
操作错误为 `INVALID_OPERATION`、`UNKNOWN_SKETCH`、
`INVALID_ITEM`、`INVALID_HASH`、`INCOMPATIBLE_PRECISION`。
