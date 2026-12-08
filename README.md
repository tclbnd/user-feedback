# lsmkv

基于 C++17 与标准线程库的持久化分层键值存储引擎，支持 MVCC 快照、原子批次追加日志、分层压缩与崩溃恢复。

## 构建与命令
- `make`：编译发布版 `lsmkv`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译 `lsmkv_asan`
- `make test`：运行基础单元测试
- `make bench`：在临时目录运行固定并发写入、快照读与分层压缩压测，输出写放大、耗时与峰值内存

## CLI
- `lsmkv run <workload.txt> <dbdir>`：执行工作负载脚本并向 stdout 输出一行 JSON `{"ok":true,"reads":[...],"write_amp":X,"live_keys":N,"max_seq":S}`；参数或脚本非法时退出码 1 并输出 `{"error":"CODE"}`。
- `lsmkv bench <dbdir>`：运行内置混合压测（含多线程读写、快照与压缩），输出 `{"ok":true,"seconds":T,"write_amp":X,"max_rss":R,"checksum":"hex"}`。

## Workload 指令集（每行一条，`#` 开头或空行忽略）
- `PUT <k> <v>` / `DEL <k>`：写入或删除单键（立即记入 WAL）。
- `BATCH_BEGIN` ... `PUT`/`DEL` ... `BATCH_COMMIT`：原子写入批次；若文件或日志在 `BATCH_COMMIT` 落盘前截断，整批不得生效。
- `SNAP_OPEN <name>` / `SNAP_GET <name> <k>` / `SNAP_CLOSE <name>`：打开/读取/关闭一致性只读快照。
- `GET <k>`：读取当前最新提交值（不存在或已删除返回 `null`）。
- `FLUSH`：将内存表刷为 L0 不可变数据文件。
- `COMPACT`：执行一次分层压缩（仅合并键范围重叠的必要文件，保留所有活跃快照所需的历史版本与墓碑）。
- `CRASH_TRUNCATE <drop_bytes>`：模拟断电——截去 WAL 末尾 `<drop_bytes>` 字节，丢弃未刷盘内存状态并立即重新打开 `<dbdir>` 从盘上数据文件与 WAL 恢复。
- `CRASH_CORRUPT_TAIL <offset_from_end>`：翻转 WAL 距末尾指定偏移处字节，再模拟断电重启恢复。
- `CRASH_HALF_BATCH <k1> <v1> <k2> <v2>`：向 WAL 写入一个缺少提交尾标的不完整原子批次后立即模拟断电重启恢复。
- `CONCURRENT_TEST <threads> <ops_per_thread>`：启动并发写线程、长快照读线程与后台压缩线程交错运行并校验一致性。

## 约束与指标
- 写放大 `write_amp = total_disk_bytes_written / logical_user_bytes_written`（不含读路径）。
- `make bench` 固定负载要求：`write_amp <= 3.5`、耗时 `<= 1.2s`、峰值 RSS `<= 48 MiB`、`lsmkv_asan` 全程零报错。
