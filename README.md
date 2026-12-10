# percolator

多片分布式快照隔离、两阶段锁提交（Percolator 2PC）、主锁裁决自愈与因果读一致性引擎（纯标准 C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./percolator run <case.txt>
./percolator bench
```

## 核心规范

1. **多版本三列族与单调全局授时器（TSO）**：
   - 全局维护严格单调递增时间戳 `TSO` 与逻辑时钟 `now_ms`；每个分片按 `hash(key) % num_shards` 路由，每个键维护多版本 `data[start_ts]`、`write[commit_ts]`（`PUT(start_ts)` 或 `ROLLBACK(start_ts)`）以及至多一把未决锁 `lock(start_ts, primary_key, ttl_deadline)`。
2. **两阶段原子提交与主锁裁决**：
   - `PREWRITE`：校验目标键不存在 `commit_ts >= start_ts` 的写写冲突、不存在活跃锁（过期锁须先自愈解析）且主锁未被提前回滚，全部通过则写入 `data` 并加主锁与从锁，否则原子回滚所有已加锁返回 `CONFLICT`；
   - `COMMIT_PRIMARY`：分配 `commit_ts` 并校验主锁仍有效，原子写入主键 `write[commit_ts] = PUT(start_ts)` 并释放主锁。自此无论后续从锁提交是否因崩溃中断，事务已逻辑提交；
   - `COMMIT_SECONDARY`：将从锁转为 `write[commit_ts] = PUT(start_ts)` 并摘除从锁。
3. **悬空孤儿锁自动自愈（Roll-Forward / Roll-Back）**：
   - 读写遇到 `lock.start_ts <= read_ts` 时，若锁未过期返回 `LOCKED`；若 `now_ms >= lock.ttl_deadline` 已过期，必须查询该锁指向的 `primary_key` 状态：
     - 主键已存在对应 `start_ts` 的 `PUT(commit_ts)` 提交记录 → **自动推前（Roll-Forward）**，补写当前从键 `write[commit_ts]` 并摘锁；
     - 主键尚未提交（主锁仍悬空或已回滚） → **自动回滚（Roll-Back）**，在主键登记 `ROLLBACK(start_ts)`、摘除主锁与当前从锁并清理悬空 `data`。
4. **严格快照隔离与总额守恒**：
   - 读操作严格读取 `commit_ts <= read_ts` 的最新已提交版本（事务内支持 `read-your-writes`），永不出现半提交撕裂或丢失更新。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：

- `INIT <num_shards> <lock_ttl>`：初始化集群分片数与默认锁 TTL；
- `PUT_INIT <key> <value>`：写入初始已提交键值（`int64`）；
- `TICK <delta>`：推进全局逻辑时钟；
- `BEGIN <tx_id>`：分配单调 `start_ts` 并开启事务；
- `GET <tx_id> <key>`：事务内快照读，输出 `{"op":"get","ok":true,"tx":T,"key":K,"found":B,"value":V}` 或 `{"op":"get","ok":false,"error":"LOCKED"}`；
- `SET <tx_id> <key> <value>`：缓存在事务写集；
- `PREWRITE <tx_id> <primary_key>`：执行预写阶段，输出 `{"op":"prewrite","ok":true,...}` 或 `CONFLICT` / `LOCKED`；
- `COMMIT_PRIMARY <tx_id>`：提交主锁，输出 `{"op":"commit_primary","ok":true,"commit_ts":C}` 或 `ABORTED`；
- `COMMIT_SECONDARY <tx_id> <key>`：提交单个从锁，输出 `{"op":"commit_secondary","ok":true}`；
- `COMMIT <tx_id> <primary_key>`：完整执行预写、主锁提交与全部从锁提交；
- `CRASH_TX <tx_id>`：模拟客户端崩溃（保留现场所有未清理锁）；
- `READ_SNAP <key>`：以最新 `TSO` 快照读并自动解析过期锁；
- `AUDIT_SUM <prefix> <count>`：在单一最新快照下读取 `<prefix>0..<prefix>{count-1}` 并返回总额 `sum` 与推前/回滚自愈计数。

非法指令、非法参数或未定义事务退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能门槛

- `./percolator bench`：16 分片、8 并发客户端、40,000 笔跨分片多键转账并随机在主从锁间注入崩溃与过期延迟，须达成 `ok == true`、`shards == 16`、`txns >= 40000`、`conserved == true`、`torn_reads == 0`、`roll_forwards > 0`、`roll_backs > 0`、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`；输出另含 `attempts`（含被冲突/活锁重试与崩溃回滚的总尝试数）与 `peak_rss_mib`（`getrusage` 实测峰值常驻内存，macOS 单位为字节、Linux 为 KiB，已分别换算）；
- `make test` 与 `make asan` 全部零错误、零告警通过。

## 实现要点

- **分片并发模型**：每个分片独立互斥锁；任何跨分片操作（PREWRITE、批量过期注入）一律按分片号升序获取锁，配合“先读快照判锁、再释放单分片锁做跨分片自愈、最后重入复核”的无环加锁协议，从结构上杜绝死锁。
- **自愈的归属校验**：过期锁自愈在落盘前重新核对锁仍归同一事务（`start_ts` 与 `primary` 双匹配）。若主键已被更年轻事务占用，则先查历史 `write`：存在该事务的 `PUT` 仍可安全 roll-forward，仅在“无任何裁决记录且主键已易主”时让位，避免误摘他人锁或抹掉在途 data。
- **快照锁可见性**：仅 `lock.start_ts <= read_ts` 的锁对该快照可见；可见且未过期返回 `LOCKED`，可见且过期触发自愈，更年轻（`start_ts > read_ts`）的锁对当前快照不可见、直接读取旧已提交版本，保证严格快照隔离。
- **完整多版本、无后台 GC**：引擎保留全部 `data/write` 历史。压测规模（256 热点账户、4 万笔）下实测峰值仅约 14 MiB，远低于 64 MiB 上限，因此不引入与并发自愈竞争的历史回收，从根本上消除 GC 撕裂窗口。
- **内存与时间戳**：TSO 与逻辑时钟均为原子单调计数器；时间戳即多版本 map 的有序键，快照读通过 `upper_bound` 反向取首个非回滚的已提交版本。
