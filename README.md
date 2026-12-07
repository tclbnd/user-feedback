# cuckoofilter

## 运行

`python3 -B cuckoofilter_check.py [--json] fixture.json`
Python 3.9+，仅用标准库。两种用法均输出 JSON。

## 输入

- 可选 `config`，默认值如下，配置均为整数。
- `num_buckets=16` 为 2 的正整数次幂，`bucket_size=4` 须为正。
- `fp_bits=8` 取 1–16，`max_kicks=32` 非负，`seed=1` 为无符号 32 位整数。
- 键用 UTF-8 编码，主桶、指纹、迁移哈希分别加前缀 `i/f/a`，取 SHA-256 前 8 字节的大端整数对各自范围取模，迁移输入为两字节大端指纹。
- 踢出步进 `s=(1664525*s+1013904223)%2**32`，取 `s>>16` 再取模，先选起桶再选槽，成功后提交种子状态。
- 可选 `ops` 数组，元素为 `["insert"|"lookup"|"delete", "键"]` 或 `["snapshot"]`。

## 输出

- `results` 按顺序给出布尔值、快照对象或 `{"error":"FILTER_FULL"}`。
- 输出和快照均含 `count`、`load_factor`、`total_kicks`、`buckets`。
- `total_kicks` 计已提交的迁移步数，桶数组按物理槽序列出整数。

成功退出 0，输入错误输出 `{"error":"CODE"}` 并退出 1，用法错误退出 2。
`INVALID_FIXTURE / INVALID_OPERATION / INVALID_KEY / INVALID_BUCKETS`
`INVALID_BUCKET_SIZE / INVALID_FP_BITS / INVALID_MAX_KICKS / INVALID_SEED`

测试 `python3 -B -m unittest discover -s tests`
参考 Fan et al. (2014), *Cuckoo Filter: Practically Better Than Bloom*。
