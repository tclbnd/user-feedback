# colbertv2

## CLI

`python3 -B colbertv2_check.py <fixture.json> [--json]`

使用 Python 3.9+ 标准库，读取 UTF-8，两种模式均输出 JSON。成功退出 `0`，输入错误 `1`，用法错误 `2`。

## 输入

- `centroids` 为 C×D 非空矩阵，`nbits` 为 1 或 2。
- `documents` 为 `{doc_id,doc_tokens,meta?}` 数组，ID 为唯一非空字符串，元数据为对象。
- `bucket_weights?`、`bucket_cutoffs?` 为有序全局表，长度分别为桶数、桶数减一。
- `query` 含非空 `q_tokens`，可选同长非负 `q_weights`（默认全 1）。
- 可选 `nprobe`（正整数，默认 1）、`k`（非负整数，默认 10）、`ndocs`（非负整数，缺省不限）、`filter`（元数据逐键匹配）。

## 输出

- `index` 含两张桶表、按质心 ID 排列的 `postings` 和按文档 ID 排列的 `documents`。
- 文档为 `{doc_id,tokens,reconstruction_rmse}`，词元为 `{centroid,residual}`。
- `probed_centroids` 按查询词元排列，`candidate_docs` 计元过滤后、限额前的文档。
- `results` 为 `{doc_id,score}` 数组，按原始分数降序、平分按 ID 升序。
- 每词元高位先填，尾部低位补零，输出小写十六进制。经验分位用 Type 7。
- 重建后再做 L2 归一化，分数及逐坐标 RMSE 保留 6 位，空文档 RMSE 为 0。

## 错误码

`{error}` 取 `BAD_FIXTURE`、`BAD_DIM`、`BAD_NBITS`、`ZERO_VECTOR`、`BAD_BUCKETS`、`BAD_DOC`、`BAD_QUERY`。

依据 [ColBERTv2](https://aclanthology.org/2022.naacl-main.272/) 与 [PLAID](https://arxiv.org/abs/2205.09707)。
