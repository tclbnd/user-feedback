# pagewal

基于 4096 字节定长页与预写日志（WAL）的并发事务存储引擎（C++17，无第三方依赖）。

## 构建与命令
- `make`：编译发布版 `pagewal`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译 `pagewal_asan` 并运行故障与并发诊断自检
- `make test`：运行基础单元测试
- `make bench`：运行 40,000 次多线程并发事务 + 周期性检查点 + 崩溃恢复压测，输出耗时、写放大与峰值内存

## CLI
- `pagewal script <db_dir> <ops.txt>`：在 `<db_dir>` 执行事务与故障演练脚本，每条查询/校验命令输出一行 JSON，全部结束输出最终状态汇总 JSON。支持指令：
  - `BEGIN <tx>`、`PUT <tx> <key> <val>`、`DEL <tx> <key>`、`COMMIT <tx>`、`ABORT <tx>`
  - `GET <tx> <key>`（`tx=0` 表示最新已提交视图；`tx>0` 表示事务自身读写视图）
  - `SNAP_OPEN <sid>`、`SNAP_GET <sid> <key>`、`SNAP_CLOSE <sid>`（只读一致快照，不受之后提交/回滚或检查点影响）
  - `FLUSH`（将当前缓冲池脏页刷写至 `data.db`）
  - `CKPT`（执行检查点）
  - `CRASH_REOPEN`（模拟突然断电丢弃全部内存态后重新打开并恢复）
  - `CRASH_TORN <key>`（模拟包含 `<key>` 所在数据页仅写入前 2048 字节半写撕裂后崩溃并重开恢复）
  - `CRASH_TRUNC_WAL <bytes>`（截断 WAL 文件尾部 `<bytes>` 字节后崩溃并重开恢复）
  - `CRASH_CORRUPT_WAL_TAIL`（破坏 WAL 末尾若干字节校验后崩溃并重开恢复）
  - `DOUBLE_CRASH_REOPEN`（模拟首次恢复中途再次断电后二次重开恢复）
  - `DUMP`（输出当前已提交全库键值对数与规范 FNV-1a 64-bit 摘要 `digest`）
- `pagewal bench <db_dir>`：执行 4 写线程 + 2 快照读线程共 40,000 次写操作、周期检查点及重启恢复验证，输出 JSON：
  `{"ok":true,"ops":40000,"seconds":T,"wal_bytes":W,"logical_bytes":L,"write_amp":A,"max_rss":R,"digest":"..."}`

## 指标要求
- Steal/No-Force 恢复、跨检查点长事务 Undo、半写撕裂页恢复、WAL 尾部截断/损坏恢复、二次崩溃幂等恢复及并发只读快照隔离全部严格正确；
- `bench` 40,000 次写入：写放大 `write_amp <= 3.5`、总耗时 `<= 0.60s`、峰值驻留内存 `<= 48 MiB`；
- `make asan` 零内存错误与未定义行为报告。
