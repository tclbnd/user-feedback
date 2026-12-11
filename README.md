# qcache

零外部依赖多标签只读查询结果缓存、负缓存防击穿、单调版本栅栏与时钟漂移防护运行时（Python 3，标准库实现）。

## 运行方式

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
python3 -m qcache run <script.txt>
python3 -m qcache bench
```

## 脚本指令协议（`<script.txt>`）

每行一条指令（忽略空行与 `#` 注释行；首条有效指令必须为 `INIT`，且全脚本仅允许初始化一次）：

- `INIT <max_bytes> <ttl_ms> <neg_ttl_ms>`：初始化缓存配额字节上限（`>= 1`）、正缓存 TTL 毫秒数（`>= 1`）与负缓存 TTL 毫秒数（`>= 1`）；
- `PUT <key> <val> <ver> [tag1 tag2 ...]`：写入正缓存条目（`ver` 为非负整数版本），可附带零或多个去重标签；
- `PUT_NEG <key> <ver> [tag1 tag2 ...]`：写入缺失负缓存条目（同样受版本栅栏约束），过期时间采用 `neg_ttl_ms`；
- `GET <key>`：查询键，输出单行 JSON：
  - 有效正缓存命中：`{"op":"get","key":"k","status":"hit","value":"v","ver":V}`
  - 有效负缓存命中：`{"op":"get","key":"k","status":"neg_hit","value":"","ver":V}`
  - 未命中或已过期：`{"op":"get","key":"k","status":"miss","value":"","ver":0}`
- `DEL <key> <ver>`：逻辑删除并推进版本栅栏至 `max(fence[key], ver)`；
- `INVALIDATE_TAG <tag>`：立即级联失效所有关联 `<tag>` 的条目并清理其在所有标签倒排索引中的引用；
- `ADVANCE <ms>`：单调时钟向前推进 `ms` 毫秒（`>= 0`）；
- `CLOCK_SET <wall_ms>`：外部墙钟跳变事件（可能发生回拨），**不得逆转单调时钟或使已存在条目的过期判定漂移**；
- `STATS`：输出单行 JSON：`{"op":"stats","entries":E,"used_bytes":B,"hits":H,"neg_hits":NH,"misses":M,"evictions":EV,"stale_rejected":SR,"tag_invalidations":TI,"mono_ms":T}`。

## 核心不变量

1. **精确字节计费与 LRU 淘汰**：
   - 每条缓存条目计费：`len(key.encode("utf-8")) + len(val.encode("utf-8")) + sum(len(t.encode("utf-8")) for t in sorted_unique_tags)`（负缓存 `val` 为空串）；
   - `GET` 命中有效正/负缓存时必须刷新该条目至 LRU 最新端；
   - 插入或更新后必须按最久未用顺序驱逐旧条目直至 `used_bytes <= max_bytes`（若单条自身字节大小超过 `max_bytes`，则仅推进版本栅栏、移除该键旧条目而不存入新条目，且绝不驱逐其他健康条目）。
2. **严格过期与单调时钟**：
   - 存入时刻为 `now_mono`，到期时刻为 `now_mono + (neg_ttl_ms if neg else ttl_ms)`；当 `cur_mono >= expire_at` 即判过期并在访问或写入清理时摘除且扣减 `used_bytes`；
   - `CLOCK_SET` 仅记录墙钟快照，绝不影响 `mono_ms` 与过期判定。
3. **版本栅栏防旧值回写**：
   - 每个键维护持久单调版本栅栏 `fence[key]`（即使该键被删除、过期、淘汰或标签失效也不清零）；
   - `PUT`/`PUT_NEG` 携带 `ver < fence[key]` 时必须拒绝写入并递增 `stale_rejected`；`ver >= fence[key]` 时推进 `fence[key] = ver` 并生效。
4. **错误处理**：缺失文件、空脚本、未 `INIT` 先操作、重复 `INIT`、未知指令或参数越界均退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。

## 性能基准（`python3 -m qcache bench`）

执行 80,000 次混合读写、标签级联失效、负缓存过期、时钟回拨与并发乱序旧版本回填竞争压测，交叉验证容量上限、零脏标签命中、零旧版本覆盖与连续运行确定性校验和一致，输出单行 JSON：

```json
{"op":"bench","ok":true,"ops":80000,"used_bytes":...,"invariants_ok":true,"checksum":"...","seconds":0.18,"peak_rss_bytes":22000000}
```

要求 `ok == true`、`ops == 80000`、`invariants_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 64 MiB`。
