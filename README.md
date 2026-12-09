# mvccwal

基于多版本并发控制（MVCC）、Ping-Pong 双槽超级块检查点与预写日志（WAL）的有序键值存储引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
make bench
```

## 数据目录与持久化规范

- `meta.a` 与 `meta.b`：Ping-Pong 双槽超级块，每次 `CKPT` 交替写入较旧的槽位（带魔数 `MVMB`、递增世代号 `gen`、检查点覆盖的 `ckpt_lsn`、快照数据文件名 `snap-<gen>.dat` 与 CRC32 校验），并至少保留最近两个完整世代对应的快照文件及能够从较旧完好世代安全重放的 WAL 日志段，确保最新超级块半写撕裂时仍可零丢失恢复至最新已提交状态。
- `wal.log`：追加式预写日志，每条记录带魔数、单调递增 `lsn`、`tx_id`、操作类型、键值载荷与 IEEE CRC32 校验。

## CLI

### 1. `mvccwal script <db_dir> <ops.txt>`

在 `<db_dir>` 执行事务、快照与故障演练脚本，空行与 `#` 注释行忽略，每条查询/提交/统计命令输出一行 JSON，全部执行完毕额外输出一行最终 `dump` 汇总 JSON（若最后一条命令不是 `DUMP`）：
- `BEGIN <tx>`：以当前最新已提交版本号启动显式读写事务 `<tx>`（正整数）
- `PUT <tx> <key> <val>` / `DEL <tx> <key>`：在事务 `<tx>` 私有写集中写入或删除键（读己之写可见，未提交前对其他事务与快照不可见）
- `COMMIT <tx>`：执行快照隔离先提交者胜（First-Committer-Wins）检测：若 `<tx>` 写集中的任意键自 `<tx>` 启动之后已被其他事务提交修改，则拒绝提交、自动中止 `<tx>` 并输出 `{"op":"commit","tx":<tx>,"ok":false,"conflict":true}`；否则分配新提交版本号、持久化 WAL 并输出 `{"op":"commit","tx":<tx>,"ok":true,"conflict":false}`
- `ABORT <tx>`：显式回滚并丢弃事务 `<tx>` 的全部未提交修改
- `GET <tx> <key>`：`tx=0` 读取最新已提交视图；`tx>0` 读取事务 `<tx>` 自身一致视图（先查私有写集再查启动快照版本）。输出 `{"op":"get","tx":<tx>,"key":"...","found":true/false,"val":"..."}`
- `SCAN <tx> <lo> <hi>`：按字节字典序返回 `[lo, hi)` 左闭右开区间内全部存活键（`lo`/`hi` 为 `*` 表示无下界/无上界），输出 `{"op":"scan","tx":<tx>,"rows":[["k","v"],...]}`
- `SNAP_OPEN <sid>` / `SNAP_CLOSE <sid>`：打开或关闭编号 `<sid>` 的只读一致快照
- `SNAP_GET <sid> <key>`：从快照 `<sid>` 读取键值，输出 `{"op":"snap_get","sid":<sid>,"key":"...","found":true/false,"val":"..."}`
- `SNAP_SCAN <sid> <lo> <hi>`：从快照 `<sid>` 执行 `[lo, hi)` 有序范围扫描，输出 `{"op":"snap_scan","sid":<sid>,"rows":[["k","v"],...]}`
- `CKPT`：将当前最新已提交视图写入新世代快照文件并交替更新 `meta.a`/`meta.b`（不得混入未提交事务写集，且不得破坏上一完好世代的可恢复性）
- `GC`：安全回收不再被任何活跃快照或进行中事务所需的过期历史版本，输出 `{"op":"gc","reclaimed":N,"versions":V}`
- `CRASH_REOPEN`：模拟突然断电丢弃全部内存态（含活跃事务与快照）并从磁盘重新打开恢复
- `CRASH_TRUNC_WAL <bytes>`：截断 `wal.log` 尾部 `<bytes>` 字节后模拟断电重开恢复
- `CRASH_CORRUPT_WAL_TAIL`：翻转 `wal.log` 末尾若干字节破坏尾记录校验后模拟断电重开恢复
- `CRASH_TORN_META`：将当前世代号最新的 `meta.a`/`meta.b` 截断并破坏校验模拟检查点元文件半写撕裂，随后断电重开恢复
- `DOUBLE_CRASH_REOPEN`：连续执行两次崩溃重开恢复以验证恢复幂等性
- `DUMP`：输出当前已提交全库存活键数、版本总数与规范 64-bit FNV-1a 摘要 `{"op":"dump","ok":true,"count":C,"versions":V,"digest":"16hex"}`（`digest` 按键字典序将每个存活键的 `key + "\0" + val + "\0"` 依次喂入 FNV-1a）

### 2. `mvccwal bench <db_dir>`

执行 4 写线程 + 2 并发快照扫描线程共 40,000 次提交写入（含覆盖、删除、周期 `CKPT`/`GC` 与重启恢复一致性校验），输出 JSON：
```json
{"ok":true,"ops":40000,"seconds":0.25,"wal_bytes":W,"logical_bytes":L,"write_amp":1.8,"count":C,"digest":"16hex"}
```

## 指标要求

- 双槽超级块撕裂恢复、First-Committer-Wins 写冲突检测、跨检查点长事务与交错未提交事务崩溃隔离、活跃快照点查/范围扫描与安全 GC、WAL 尾损与二次崩溃幂等全部严格正确；
- `bench` 40,000 次写入：写放大 `write_amp <= 3.5`、总耗时 `<= 0.60s`、峰值驻留内存 `<= 48 MiB`；
- `make asan` 零内存错误、数据竞争与未定义行为报告。
