# ebrhash

支持无锁读、在线渐进式翻倍扩容与纪元延迟内存回收（EBR）的并发键值哈希表引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./ebrhash run <case.txt>
./ebrhash bench
```

## 核心架构与内存安全规范

- **纪元延迟内存回收（EBR）**：
  - 维护全局单调递增纪元 `epoch` 与读线程临界区登记槽；任何被删除、被覆写或因桶迁移淘汰的旧节点及旧桶表不得立即释放，必须打上当前 `retire_epoch` 挂入待回收列表。
  - 仅当某个待回收对象的 `retire_epoch` 严格小于全部当前活跃读线程的最小钉住纪元（或无活跃读线程）时才可实际释放；若存在停滞慢读线程，其钉住纪元及之后退休的对象必须安全保留不发生悬空释放，待该线程退出临界区后执行回收须 100% 清零（`pending_retired == 0`）。
- **在线渐进式翻倍扩容**：
  - 负载达到上限或显式触发扩容时，分配 2 倍容量新桶表并按桶逐步迁移；迁移中的读写必须线性一致：绝不丢键、绝不出现重复键、绝不把新写入遗漏在即将淘汰的旧表中；无锁读线程可安全遍历过渡期双表且在 ASan/UBSan 下零 Use-After-Free。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：
- `INIT <initial_cap>`：初始化表（2 的幂，范围 `[4, 1048576]`）；
- `PIN <reader_id>` / `UNPIN <reader_id>`：模拟读线程进入或退出读临界区（`0 <= reader_id < 64`）；
- `PUT <key> <val>`：插入或更新 64 位整数键值（覆写旧值须创建新节点并退休旧节点）；
- `DEL <key>`：删除键并退休旧节点；
- `GET <key>`：查询键，输出 `{"op":"get","key":K,"found":true|false,"val":V}`；
- `RESIZE_START` / `RESIZE_STEP <buckets>`：显式开启翻倍扩容或增量迁移指定桶数；
- `RECLAIM`：推进纪元并回收所有已越过安全纪元门槛的退休对象，输出 `{"op":"reclaim","epoch":E,"freed_now":F,"pending_retired":P,"total_reclaimed":T}`；
- `STATS`：输出 `{"op":"stats","size":S,"capacity":C,"resizing":B,"resizes_completed":R,"epoch":E,"pending_retired":P,"total_reclaimed":T,"active_readers":A}`；
- `SNAPSHOT`：扫描全表校验零重复键并输出 `{"op":"snapshot","count":N,"duplicates":0,"xor_hash":"..."}`（`xor_hash` 为所有存活 `(key, val)` 经 SplitMix64 混合后的 16 位十六进制异或摘要）。

非法脚本指令退出码 `1` 并打印 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与并发压测要求

- `./ebrhash bench`：8 线程并发 400,000 次插/改/删/查 + 至少 12 次翻倍在线扩容 + 模拟慢读停滞线程及退出后全量回收校验，须达成 `ok == true`、`resizes_completed >= 12`、`pending_retired == 0`、`duplicates == 0`、`lost_keys == 0`、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
