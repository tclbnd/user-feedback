# walengine — 零依赖 CRC32-WAL、分层 LSM 墓碑防复活与 MVCC 快照存储引擎

## 概览

`walengine` 是纯 C++17 实现的零外部依赖嵌入式持久化键值存储引擎，支持带 IEEE CRC32 校验的预写日志（WAL）、半写撕裂尾安全崩溃恢复、不可变多层级有序 SSTable 刷盘与合并（L0 / L1 / L2）、墓碑（Tombstone）防复活、以及基于单调序列号（MVCC）的只读快照点查与闭区间范围扫描。

## 构建与运行

```bash
make all
./walengine run <db_dir> <script.txt>
./walengine bench
make test
make asan
```

## 持久化与并发快照语义

- **持久化目录 `<db_dir>`**：引擎在 `<db_dir>` 下维护：
  - `wal.log`：追加式二进制日志，每条记录包含 `seq(u64)`、`op(u8: 1=PUT, 2=DEL)`、`key_len(u32)`、`val_len(u32)`、`key`、`val` 及覆盖前导头与载荷的 IEEE `crc32(u32)`；
  - `manifest.txt`：记录已落盘各层 SSTable 文件编号、层级（`0/1/2`）与当前最大已刷盘序号；
  - `sst_<id>.bin`：按 `(key 升序, seq 降序)` 严格排序且自带尾部 CRC32 校验的不可变有序数据文件；
- **撕裂尾崩溃恢复（Torn-Write Recovery）**：打开或 `REOPEN` 数据库时，先加载 `manifest.txt` 对应的全部 SSTable，再顺序校验并重放 `wal.log`；一旦在日志尾部遇到不足完整记录头/载荷或 CRC32 不匹配的半写撕裂字节，必须立即截断丢弃该损坏尾部并完整保留此前所有合法记录，不得报错退出或丢失已刷盘数据。
- **分层合并与防墓碑复活（Compaction & Tombstone Preservation）**：
  - `FLUSH`：将当前 MemTable 按 `(key 升序, seq 降序)` 刷盘为新的 L0 SSTable，更新 `manifest.txt` 并清空已刷盘 `wal.log`；
  - `COMPACT <level>`（`level` 为 `0` 或 `1`）：将 `level` 层全部 SSTable 与 `level + 1` 层全部 SSTable 归并排序为 `level + 1` 层的新 SSTable；
  - **版本与墓碑保留铁律**：
    1. 只要存在活跃快照（`SNAPSHOT` 创建且未 `RELEASE_SNAP`），任意快照序号 `snap_seq` 可见的最新历史版本（`entry.seq <= snap_seq` 中最大者）绝不得在压缩合并中丢失；
    2. 在 `level == 0`（合并到 L1）且 L2 仍存在 SSTable 时，**绝不能丢弃任何 `DEL` 墓碑**（否则 L2 中的旧值会复活！）；仅当合并进入最底层（没有更深层包含任何 SSTable）且无活跃快照早于该墓碑时，才可安全清除 `DEL` 墓碑；
- **多版本读与闭区间范围扫描**：
  - 所有读操作对给定键取 `seq <= read_seq` 的最新版本；若最新版本为 `DEL` 或不存在则判为 `found: false`；
  - `SCAN` / `SCAN_AT` 对 `[start_key, end_key]` 闭区间内所有存活键按字典序升序输出 `[[key, val], ...]`（不含已删除键）。

## 脚本指令集（`script.txt`）

每行一条指令（忽略空行与 `#` 注释；键和值为不含空白的可见 ASCII 字符串）：

- `PUT <key> <val>`：写入键值对并分配新递增序号；
- `DEL <key>`：写入删除墓碑并分配新递增序号；
- `GET <key>`：输出 `{"op":"get","key":"k","found":true|false,"value":"v"}`（未找到时 `value` 为 `""`）；
- `SCAN <start> <end>`：输出 `{"op":"scan","count":C,"items":[["k","v"],...]}`；
- `SNAPSHOT <snap_id>`：记录当前最新序号为活跃只读快照 `snap_id`（整数 `>= 1`，不得重复活跃），输出 `{"op":"snapshot","id":ID,"seq":S}`；
- `RELEASE_SNAP <snap_id>`：释放活跃快照 `snap_id`；
- `GET_AT <snap_id> <key>`：按活跃快照 `snap_id` 读取，输出 `{"op":"get_at","id":ID,"key":"k","found":true|false,"value":"v"}`；
- `SCAN_AT <snap_id> <start> <end>`：按活跃快照 `snap_id` 闭区间扫描，输出 `{"op":"scan_at","id":ID,"count":C,"items":[...]}`；
- `FLUSH`：将 MemTable 刷盘到 L0；
- `COMPACT <level>`：执行 `level -> level + 1` 层归并压缩（`level` 为 `0` 或 `1`）；
- `CORRUPT_WAL_TAIL <bytes>`：向 `wal.log` 末尾追加 `<bytes>` 字节半写撕裂垃圾数据（模拟掉电半写）；
- `REOPEN`：丢弃全部内存态（MemTable 与活跃快照表清空），从 `<db_dir>` 磁盘文件重新打开并恢复；
- `STATS`：输出 `{"op":"stats","seq":S,"l0":N0,"l1":N1,"l2":N2,"mem_entries":M,"live_keys":K}`。

遇到文件缺失、空脚本、非法指令、未知快照 ID 或非法参数时，返回退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。

## 基准命令 `./walengine bench`

在独立临时目录执行 `100,000` 次混合覆盖写入与墓碑删除、多轮 `FLUSH` 与多层 `COMPACT`、两次模拟撕裂尾崩溃 `REOPEN` 恢复，独立交叉核验全部存活键值与 0 墓碑复活，输出单行 JSON：

```json
{"ok":true,"ops":100000,"live_keys":...,"recovery_ok":true,"no_resurrection":true,"checksum":"...","seconds":0.095000,"peak_rss_bytes":20971520}
```

验收指标：`ok == true`、`ops == 100000`、`recovery_ok == true`、`no_resurrection == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
