# bm25idx

大规模稀疏倒排索引的批量 BM25 Top-K 检索。使用 Python 3.9+ 标准库和 C11，无第三方依赖。

## 构建与命令

```sh
make
make test
make asan
python3 -B bm25idx.py gen --out <dir> --docs N --vocab V [--updates U] [--queries Q] [--top-k K] [--terms T] [--seed S]
python3 -B bm25idx.py search --corpus <corpus.bin> --queries <queries.bin> [--updates <updates.bin>]
python3 -B bm25idx.py bench [--docs 200000] [--vocab 20000] [--updates 10000] [--queries 2000]
```

`make` 生成共享库 `libbm25core.dylib`。`make asan` 编译并运行带 AddressSanitizer 与 UndefinedBehaviorSanitizer 的原生程序 `bm25core_asan`。`make bench` 等价于上述标准基准命令。`gen` 按种子确定性产出 `corpus.bin`、`updates.bin`、`queries.bin`，同种子同参数的三个文件逐字节一致，成功输出 `ok, docs, vocab, updates, queries, out`。

## 索引流格式

三类文件都是小端定长编码，读取普通文件，拒绝截断、尾随字节与非法字段。

语料 `corpus.bin`：32 字节文件头为 8 字节魔数 `BM25CRP1` 和三个 int64 `(doc_count, vocab_size, posting_count)`，三个计数都必须大于零。随后是恰好 `doc_count` 条文档记录，每条先是 24 字节头 `doc_id`(uint32)、`tenant_id`(int32)、`ts`(int64)、`tags_mask`(uint32)、`term_count`(uint16)、`doc_len`(uint16)，再接 `term_count` 条 6 字节正文项 `term_id`(uint32)、`tf`(uint16)。`doc_id` 必须大于零且在文件内严格递增；`tenant_id` 不得为负；`term_count` 取 1 到 256；`doc_len` 取 1 到 4096 且不小于本文档各 `tf` 之和；正文项的 `term_id` 必须小于 `vocab_size` 且在文档内严格递增；`tf` 必须大于零。各文档正文项条数之和必须等于 `posting_count`。

更新日志 `updates.bin`：16 字节文件头为魔数 `BM25UPD1` 和 int64 `entry_count`。每条记录先是 26 字节头 `op`(uint16)、`doc_id`(uint32)、`tenant_id`(int32)、`ts`(int64)、`tags_mask`(uint32)、`term_count`(uint16)、`doc_len`(uint16)，`op` 为 2 时再接 `term_count` 条 6 字节正文项。`op=1` 表示删除，`term_count` 必须为零，其余字段忽略；`op=2` 表示整条覆盖，`term_count` 必须大于零，正文项与 `doc_len` 的校验同语料。`doc_id` 必须在语料中存在，否则整批失败。日志按文件顺序生效：重复删除同一文档是幂等的，覆盖已删除的文档会让它带着新内容重新生效，覆盖同一文档多次以最后一条为准。

查询批 `queries.bin`：16 字节文件头为魔数 `BM25QRY1` 和 int64 `query_count`。每条查询先是 28 字节头 `term_count`(uint16)、`top_k`(uint16)、`tenant_id`(int32)、`ts_min`(int64)、`ts_max`(int64)、`tags_mask`(uint32)，再接 `term_count` 条 uint32 词项编号。词项编号必须小于 `vocab_size`，允许重复、允许任意顺序。

## 检索语义

设活文档集合为应用完更新日志后仍然有效的文档，`N` 为其数量，`avgdl` 为其 `doc_len` 的算术平均，`df(t)` 为其中包含词项 `t` 的文档数。常数取 `k1 = 1.2`、`b = 0.75`。

```text
IDF(t)      = ln(1 + (N - df(t) + 0.5) / (df(t) + 0.5))
w(t, d)     = IDF(t) * (tf(t, d) * (k1 + 1)) / (tf(t, d) + k1 * (1 - b + b * doc_len(d) / avgdl))
score(q, d) = Σ_t qtf(t, q) * w(t, d)
```

`qtf(t, q)` 为词项 `t` 在该查询中出现的次数，查询里重复的词项按出现次数累加权重。求和按词项编号升序进行，只累加该文档确实包含的词项。`N`、`avgdl`、`df` 都必须反映更新之后的活文档，被删除或被覆盖的旧版本内容不得参与任何一项统计，也不得出现在结果里。

一条查询的候选文档需同时满足：`tenant_id` 为 -1 时不限租户，否则必须精确相等；`ts` 落在闭区间 `[ts_min, ts_max]` 内；`tags_mask` 为零时不限标签，否则必须满足 `(doc_tags_mask & req_mask) == req_mask`。`ts_min` 大于 `ts_max` 时该查询没有候选。

结果按 `score` 从高到低排列，得分之差不超过 `1e-12` 的文档视为并列，并列的文档按 `doc_id` 升序排列，截断在排序之后进行。`top_k` 为零、`term_count` 为零、查询词项都不在活文档中出现、或没有候选通过过滤时，该查询返回空列表且不报错。`top_k` 大于命中数时返回全部命中。

## 命令输出

`search` 输出 `ok, docs_total, docs_active, postings, avgdl, queries, returned, seconds, results`。`results` 与查询顺序一致，每项是 `{doc_id, score}` 的有序数组。`docs_active` 为活文档数，`postings` 为活文档的正文项总数。

`bench` 生成 `docs` 篇文档、`updates` 条更新与 `queries` 条查询（每条含 2 到 6 个词项、过滤条件与 `top_k`），输出 `ok, docs, vocab, updates, queries, top_k, generation_seconds, seconds, rss_bytes, docs_active, postings, avgdl, returned, scored, checksum, score_sum`。`generation_seconds` 只覆盖输入生成，`seconds` 覆盖从加载语料到整批查询结束的全过程，`rss_bytes` 为整个进程的峰值驻留字节数，`checksum` 由逐条命中数与 `doc_id` 序列算出，同参数重复运行必须一致。

## 容量与错误码

单批查询条数上限 65536，单条查询词项上限 64，`top_k` 上限 4096，一批查询的 `top_k` 之和上限 1048576。失败时输出 `ok=false` 与 `error_code`：`ERR_IO`（文件访问失败）、`ERR_FORMAT`（文件格式或字段非法）、`ERR_ARGUMENT`（参数数值无效，含 `top_k` 超限）、`ERR_QUERY_CAP`（批量条数或词项数超限）、`ERR_MEMORY`（无法分配工作区）。任何一条查询失败即整批失败。全部成功退出 0，任务失败退出 1，命令行语法错误退出 2，共享库无法加载退出 3。输出为严格 JSON。

## 指标要求

- 标准基准为 20 万篇文档、2 万词汇、1 万条增量更新与删除、2000 条批量查询、`top_k=10`。`seconds` 不超过 0.18 秒，`rss_bytes` 不超过 48 MiB。
- 同一组输入在带更新与不带更新两种情况下都要与精确穷举打分一致；增量删除、整条覆盖、并列打平、重复词项、全部删空等情况下的得分与排序必须可逐值复算。
- 用外部构造的 20 万篇文档输入执行 2000 条批量查询时，`search` 整轮墙钟不超过 0.75 秒、峰值驻留不超过 48 MiB。
- `make asan` 在正常批量检索、容量边界、空查询、零 `top_k`、删空索引、截断与损坏输入上零内存错误与未定义行为报告。
