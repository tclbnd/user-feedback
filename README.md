# minhashlsh — 预训练语料 MinHash + LSH 分桶与并查集聚类去重引擎

纯 Python 3.9+ 标准库实现的文本近重复检测与语料去重引擎，支持字符/词级 k-Shingling、61-bit 梅森素数通用哈希族 MinHash 签名、带 Band 索引隔离的 LSH 候选召回、精确/估计 Jaccard 复核与并查集传递闭包聚类。

## CLI 契约

```bash
python3 -B minhashlsh_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）、`documents`（`[{"doc_id": str, "text": str}]`，`doc_id` 非空且唯一）与非空 `operations` 列表：
  - `deduplicate`：
    - `shingle_mode`（`"word"` | `"char"`）、`shingle_k`（正严格整数）；
    - `num_perm`（正严格整数）、`seed`（严格整数）、`bands`（正严格整数）、`rows`（正严格整数）；
    - `threshold`（`0.0 <= t <= 1.0`）、`verify_mode`（`"exact"` | `"minhash"` | `"none"`）；
    - 可选 `keep_policy`（`"first_id"` | `"longest"`，默认 `"first_id"`）。
  - `pair_similarity`：`doc_a`, `doc_b`, `shingle_mode`, `shingle_k`, `num_perm`, `seed`。

## 核心算法规范

- **k-Shingling 与空文档**：
  - `word` 模式：按 `[0-9a-zA-Z_]+|[\u4e00-\u9fff]` 转小写切分词元，取长度为 `k` 的连续词元以单空格拼接去重成集合；若词元数 `0 < n < k`，将全部词元拼成唯一 1 个 shingle。
  - `char` 模式：转小写并将连续空白折叠为单空格并去除首尾空白，取长度 `k` 的连续子串去重成集合；若长度 `0 < n < k`，整串作为唯一 1 个 shingle。
  - 无任何有效 shingle 的空文档不进入任何 LSH 桶，其与任意文档（含另一空文档）的精确/估计 Jaccard 均为 `0.0`。
- **确定性 MinHash（`P = (1 << 61) - 1`）**：
  - 每个 shingle `s` 基础哈希 `x = int.from_bytes(blake2b(s.encode("utf-8"), digest_size=8).digest(), "big") % P`；
  - 第 `i` 个排列系数（`0 <= i < num_perm`）：`a_i = ((i + 1) * 6364136223846793005 + seed * 1442695040888963407) % (P - 1) + 1`，`b_i = ((i + 1) * 2862933555777941757 + seed * 3037000493) % P`；
  - 签名 `sig[i] = min((a_i * x + b_i) % P)`（空文档签名全为 `P`）；估计 Jaccard 为两非空文档签名同位相等比例。
- **LSH 分桶与复核聚类**：
  - 若 `bands * rows > num_perm`，返回 `ok: false, error_code: "INVALID_LSH_CONFIG"`。
  - 取前 `bands * rows` 维拆为 `bands` 段，每段桶键必须包含段编号 `(band_idx, tuple(slice))` 防止跨段串桶；同桶非空文档生成唯一无序候选对 `(u, v)`（`u < v`）。
  - 按 `verify_mode` 过滤候选对：`exact` 要求精确 Jaccard `>= threshold`、`minhash` 要求估计 Jaccard `>= threshold`、`none` 直接保留全部候选对。
  - 用并查集对全部确认重复对构建传递闭包连通分量：每簇仅保留 1 篇代表（`first_id` 取字典序最小 `doc_id`；`longest` 取原始 `len(text)` 最大，平分取字典序最小 `doc_id`），其余归入 `dropped_ids`。输出浮点保留 `6` 位小数。

## 输出契约

- `deduplicate`：`{"op": "deduplicate", "ok": bool, "error_code": str|null, "kept_ids": [str]|null, "dropped_ids": [str]|null, "clusters": [{"representative": str, "members": [str]}]|null, "candidate_pair_count": int|null, "verified_pairs": [{"a": str, "b": str, "exact_jaccard": float, "est_jaccard": float}]|null}`
- `pair_similarity`：`{"op": "pair_similarity", "ok": bool, "error_code": str|null, "exact_jaccard": float|null, "est_jaccard": float|null, "shingle_counts": [int, int]|null}`
