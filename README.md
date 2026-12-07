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

## 草图语义

草图以 64 位哈希的低 `p` 位选取桶，其余高位计算首个 1 位的位置作为
寄存器值。稀疏模式只在字典中保存非空桶；非空桶超过 `sparse_threshold`
时一次性展开为稠密寄存器数组并累计一次升级，此后不再回退。
`occupied` 始终是非空桶数，`promotions` 是累计升级次数。

估计保留原始 HyperLogLog 公式；当原始估计不超过 2.5*m 且存在空桶时，
改用空桶修正（线性计数）`m * log(m / 空桶数)`。空草图估计为零。
`rse` 恒为 `1.04 / sqrt(m)`。

`merge` 逐桶取最大值，将同精度 `source` 汇入目标草图，目标自身也会因
非空桶增长而升级；精度不同报 `INCOMPATIBLE_PRECISION`。
`intersection` 对去重后的 `names` 组合逐桶取最大值得到并集寄存器，再用
容斥原理 `Σ(-1)^(k+1) 并集估计` 估算同时触达人数，结果下限为零；
成员精度不同报 `INCOMPATIBLE_PRECISION`。

错误为 `{"error":{"code":"BAD_FIXTURE"}}` 形式。
配置错误为 `INVALID_PRECISION`、`INVALID_THRESHOLD`。
操作错误为 `INVALID_OPERATION`、`UNKNOWN_SKETCH`、
`INVALID_ITEM`、`INVALID_HASH`、`INCOMPATIBLE_PRECISION`。
`INVALID_OPERATION` 覆盖未知 `op` 以及缺失或不合法的 `name` /
`source` / `names`，`UNKNOWN_SKETCH` 专指名称合法但未定义。
