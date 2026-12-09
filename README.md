# ringwal

固定 8 槽环形分段预写日志多版本键值存储引擎（C++17 + POSIX，零第三方依赖）。

## 构建与运行

```sh
make all
./ringwal script <db_dir> <ops_file>
./ringwal bench <db_dir>
make test
make asan
```

## 磁盘布局与环形世代规范

- 环形段池固定为 8 个槽位：`ring-0.seg` .. `ring-7.seg`。
- **段首部（24 字节，小端）**：`magic[8]="RSEG1\0\0\0"`, `slot(u32)`, `gen(u64)`, `crc32(u32)`（覆盖前 20 字节）。
- **日志记录（32 字节头 + key + val，小端）**：`magic[4]="RREC"`, `op(u8: 1=PUT, 2=DEL, 3=TX_BEGIN, 4=TX_COMMIT)`, `rsv(u8: 0)`, `klen(u16)`, `vlen(u32)`, `seq(u64)`, `gen(u64)`, `crc32(u32)`（覆盖前 28 字节 + 载荷）。
- 复用回收段槽时单调递增 `gen`，从文件偏移 0 覆写新段头与新记录（保留磁盘上原有文件长度以便模拟循环块区）。重开恢复扫描每个段时，一旦遇到魔数/校验失败、截断或 **`rec.gen != seg_header.gen`**，立即终止该段扫描，丢弃其后所有字节（防止上一圈旧日志复活）。
- **双槽超级块**：`SUPER_A` 与 `SUPER_B`（各 56 字节：`RSUP1\0\0\0`, `version(u64)`, `ckpt_seq(u64)`, `next_gen(u64)`, `active_slot(u32)`, `used_mask(u32)`, `min_valid_gen(u64)`, `crc32(u32)`, `pad(u32)`），交替通过临时文件落盘并重命名；恢复时优先加载校验合法且 `version` 最大的槽位，若较新槽损坏则自动回退到另一完好槽位，并结合 `ckpt.dat` 与磁盘上世代不低于 `min_valid_gen` 的段按 `gen` 升序重放。
- **检查点文件**：`ckpt.dat` 原子替换落盘当前 `committed_seq` 的全量存活键值状态。

## 轮转与快照保护回绕规则

- 当前活动段累计写入达到 64 条记录（或显式执行 `ROTATE`）时封存并切换至下一空闲槽位 `(slot + 1) % 8`；若 8 槽全部在用，先尝试自动回收；若仍无空闲槽位，写入命令失败并输出 `{"op":"...","ok":false,"error":"RING_FULL"}`。
- `RECLAIM` 仅回收满足以下全部条件的段槽：① 非当前活动段；② 段内最大提交序号 `max_seq <= ckpt_seq`；③ **不存在任何 `snap_seq < ckpt_seq` 的活跃只读快照**（一旦存在早于检查点的活跃快照，旧段槽被钉住保护，`reclaimed = 0`；全部此类快照 `CLOSE` 后再次 `RECLAIM` 即可回收）。

## 脚本指令与输出（每条输出单行 JSON）

- `PUT <k> <v>` / `DEL <k>`：独立提交（自动分配新 `seq`）；位于 `BEGIN`..`COMMIT` 内则暂存至事务。
- `BEGIN` / `COMMIT` / `ABORT`：原子多键事务（未提交或尾损崩溃时全量回滚）。
- `GET <k>` / `SCAN <lo> <hi>`：线性读取当前最新已提交视图（`SCAN` 左闭右开字典序，`*` 表示无界）。
- `SNAP` / `SGET <id> <k>` / `SSCAN <id> <lo> <hi>` / `CLOSE <id>`：进程内隔离只读快照（ID 从 1 递增）。
- `ROTATE` / `CHECKPOINT` / `RECLAIM`：段轮转、持久化检查点与安全回绕回收。
- `CRASH_REOPEN` / `CRASH_TRUNC_ACTIVE <bytes>` / `CRASH_CORRUPT_TAIL <bytes>` / `CRASH_STALE_SUPER`：持久化崩溃注入与重开（重开清空内存活跃快照）。
- `STATS`：输出 `committed_seq`, `ckpt_seq`, `active_slot`, `used_slots`, `free_slots`, `versions`, `digest`（当前存活键值按字典序 `k=v\n` 的 16 位十六进制 FNV-1a 64 哈希）。
- `CONCURRENT_TEST <writers> <readers> <ops>`：进程内多线程并发一致性压测。
