# bptwal

定长页 B+ 树持久化有序索引（完整页分裂、删除下溢借位/合并与叶链维护）与带 CRC32 校验的预写日志（WAL）原子崩溃恢复引擎（纯标准 C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./bptwal run <case.txt>
./bptwal bench
```

## 核心规范

1. **定长阶数 B+ 树完整分裂、合并与结构不变量**：
   - 每个叶节点与内部节点受给定阶数 `order`（键上限 `order`、非根节点下限 `floor(order / 2)`）严格约束；
   - 插入满页时执行分裂（Split）并逐层上推路由键；删除导致下溢时严格执行向相邻兄弟借键（Redistribute）或与兄弟合并（Merge）并支持根降高；
   - 维护叶节点双向链表（`prev`/`next`），支持高效 `RANGE <lo> <hi> <limit>` 有序范围扫描；`CHECK` 指令全面验证所有叶深度一致、键严格升序、节点占用率合规、叶链表与树遍历完全一致。
2. **预写日志（WAL）CRC32 校验与任意字节截断原子崩溃恢复**：
   - 事务支持 `TX_BEGIN`、`TX_PUT`、`TX_DEL`、`TX_COMMIT`、`TX_ABORT` 及 `CHECKPOINT`；所有日志记录携带长度与 IEEE 802.3 CRC32 校验码；
   - `CRASH_REOPEN [truncate_tail_bytes]` 模拟进程突然断电（可选截断 WAL 尾部指定字节数模拟半截刷盘），清空内存索引并从最新检查点与 WAL 文件重放恢复：
     - 所有具有完整合法 `COMMIT` 日志的事务 100% 持久生效（Redo）；
     - 所有未提交、显式 `ABORT` 或 `COMMIT` 记录被截断/CRC 损坏的事务 100% 原子回滚（Undo）；
     - 尾部残缺/损坏日志字节自动安全截除，恢复后可继续正常提交新事务。
3. **严格输入校验**：
   - 非法指令、非法阶数（`< 4`）、不存在/重复事务、非数值参数均退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：

- `OPEN <dir_path> <order>`：在指定目录打开或初始化数据库（`order >= 4`）；
- `TX_BEGIN <tx_id>`、`TX_PUT <tx_id> <key_i64> <val_i64>`、`TX_DEL <tx_id> <key_i64>`、`TX_COMMIT <tx_id>`、`TX_ABORT <tx_id>`；
- `GET <key_i64>`：输出 `{"op":"get","ok":true,"found":B,"value":V}`；
- `RANGE <lo_i64> <hi_i64> <limit>`：输出闭区间 `[lo, hi]` 内升序最多 `limit` 对 `[[k,v],...]`；
- `CHECKPOINT`：持久化当前已提交树快照并截断已完成日志，输出 `{"op":"checkpoint","ok":true,"keys":K,"pages":P,"height":H}`；
- `CRASH_REOPEN <truncate_tail_bytes>`：丢弃内存态、按需截断 WAL 尾部并执行崩溃恢复，输出 `{"op":"crash_reopen","ok":true,"replayed_commits":RC,"rolled_back":RB,"truncated_corrupt_bytes":TB,"keys":K}`；
- `CHECK`：验证全部 B+ 树不变量，输出 `{"op":"check","ok":true,"valid":B,"keys":K,"height":H,"pages":P,"splits":SP,"merges":MG}`。

## 性能门槛

- `./bptwal bench`：50,000 次随机键插入 + 20,000 次删除（触发大量分裂与合并）+ 1,000 次范围扫描 + 20 次模拟断电截断重启并校验与参考态 100% 逐键一致与树不变量合法，须达成 `ok == true`、`valid == true`、`exact_match == true`、`splits > 0`、`merges > 0`、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
