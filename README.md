# pagedkv — vLLM PagedAttention KV-Cache 物理块表、CoW 分叉与前缀缓存管理器

纯 Python 3.9+ 标准库实现的推理引擎分页 KV-Cache 物理块管理器，支持按块分配、Copy-on-Write（CoW）分叉写隔离、满块前缀哈希共享与 LRU 驱逐、以及抢占换出/换入（Swap Out/In）原子回滚。

## CLI 契约

```bash
python3 -B pagedkv_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- 顶层含 `name`（非空字符串）、`num_blocks`（正严格整数）、`block_size`（正严格整数）、可选 `enable_prefix_caching`（默认 `false`）与非空 `operations` 列表：
  - `allocate`：`seq_id`（非空字符串）、`tokens`（整数列表）；
  - `append`：`seq_id`、`token`（严格整数）；
  - `fork`：`src_seq_id`、`dst_seq_id`；
  - `free`：`seq_id`；
  - `swap_out`：`seq_id`；
  - `swap_in`：`seq_id`；
  - `inspect`：无额外字段。

## PagedAttention 物理块管理规范

- **物理块分配与 LRU 驱逐**：物理块编号 `0..num_blocks-1`。优先从空闲池取**最小编号**空闲块；若空闲池空且开启前缀缓存，从 `ref_count == 0` 的缓存满块中按 **LRU（最久未访问）** 顺序驱逐最老块并清除其缓存映射；若仍无可用块则本次操作**原子回滚**（不修改任何块或引用计数）并报 `OUT_OF_MEMORY`。
- **前缀哈希共享（`enable_prefix_caching=true`）**：仅完整填满 `block_size` 个 token 的块可建立前缀链键 `(parent_hash, tuple(block_tokens))`（首块 `parent_hash = None`）。`allocate` / `swap_in` 顺序匹配前缀链：命中满块直接复用并将 `ref_count += 1`（若该块原本在 `ref_count == 0` 可驱逐 LRU 池中，须将其移出驱逐池并激活）；一旦某块未命中，后续块停止匹配并分配新块。新满块若其前缀键尚未注册则加入缓存，否则保留原缓存项。
- **Copy-on-Write (`fork` & `append`)**：`fork` 零拷贝复用源序列 `block_table` 并将每块 `ref_count += 1`（源须为 `active`，目标不得已存在）。`append` 向未满末块写入时，若该末块 `ref_count > 1`，须触发 CoW：分配 1 个新块拷贝原末块 token 后再追加新 token，旧块 `ref_count -= 1`、新块 `ref_count = 1`；若刚写满且开启前缀缓存且尚未注册则注册缓存。末块已满或序列为空时分配新块写入。
- **释放与抢占（`free` / `swap_out` / `swap_in`）**：`free` 与 `swap_out` 将序列所占每块 `ref_count -= 1`；当某块 `ref_count` 降至 `0` 时，若仍在前缀缓存映射中则保留内容并追加至可驱逐 LRU 队尾，否则立即清空并归还空闲池。`swap_out` 仅限 `active` 序列（状态变为 `swapped` 并保存其逻辑 token 序列）；`swap_in` 仅限 `swapped` 序列，按 `allocate` 规则重新恢复为 `active`。`free` 可释放 `active` 或 `swapped` 序列。
- **错误码**：`SEQ_EXISTS`、`UNKNOWN_SEQ`、`SEQ_NOT_ACTIVE`、`SEQ_NOT_SWAPPED`、`OUT_OF_MEMORY`。

## 输出契约

- 变更操作返回：`{"op": str, "ok": bool, "error_code": str|null, "seq_id": str, "block_table": [int]|null, "cow_triggered": bool, "cache_hits": int, "evicted_blocks": [int]}`（`fork` 的 `seq_id` 为 `dst_seq_id`）。
- `inspect` 返回：`{"op": "inspect", "ok": true, "error_code": null, "free_blocks": [int], "evictable_cache_lru": [int], "ref_counts": {str(bid): int}, "active_seqs": {seq_id: {"block_table": [int], "tokens": [int]}}, "swapped_seqs": [str]}`（`swapped_seqs` 升序，`ref_counts` 仅含 `>0` 项）。
