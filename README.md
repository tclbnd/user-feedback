# lockmgr

四级层次（库/表/页/行）多粒度意向锁、公平升级队列与实时等待图死锁检测事务锁管理器（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./lockmgr run <case.txt>
./lockmgr bench
```

## 锁模式、相容矩阵与层次前置规范

- 五种锁模式：`IS`、`IX`、`S`、`SIX`、`X`，相容矩阵如下：
  - `IS` 与 `IS, IX, S, SIX` 相容；
  - `IX` 与 `IS, IX` 相容；
  - `S` 与 `IS, S` 相容；
  - `SIX` 仅与 `IS` 相容；
  - `X` 与全部五种模式均冲突。
- 四级资源路径：`db:<d>`、`db:<d>/tbl:<t>`、`db:<d>/tbl:<t>/pg:<p>`、`db:<d>/tbl:<t>/pg:<p>/row:<r>`。
  - 在非顶层资源申请 `IS` 或 `S` 前，同一事务须在直接父级持有 `IS`、`IX` 或 `SIX`；
  - 在非顶层资源申请 `IX`、`SIX` 或 `X` 前，同一事务须在直接父级持有 `IX` 或 `SIX`；
  - 违反父级前提时拒绝请求并返回 `INVALID_HIERARCHY`。
- **同事务锁升级与格合并**：同事务已持模式 `A` 再次申请 `B`，合并为最小上界 `join(A, B)`（例如 `S + IX -> SIX`、`IS + IX -> IX`、`S + X -> X`）。若与其它持有者冲突则进入升级等待（优先于普通新等待者）；若存在其他待升级事务或等待图形成环路，则按“中止环内最大 `txn_id`（最年轻事务）”规则立即死锁中止并自动释放其全部已持锁。
- **防写饥饿公平排队**：若资源队列中已有任意等待者，后续新来的非持锁事务不得插队绕过排队请求（即使与当前持有者相容），须依次入队等待。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：
- `BEGIN <txn_id>`：开启事务（正整数 ID）；
- `LOCK <txn_id> <resource> <IS|IX|S|SIX|X>`：申请加锁或升级，输出单行 JSON `{"op":"lock","txn":T,"res":"R","mode":"M","status":"GRANTED|WAITING|INVALID_HIERARCHY|DEADLOCK_ABORT|TXN_ABORTED","aborted":[...],"woken":[[txn,res,mode],...]}`；
- `COMMIT <txn_id>` / `ABORT <txn_id>`：提交或回滚事务，释放其所有层级锁并按公平队列唤醒后续等待者，输出 `{"op":"commit|abort","txn":T,"released":K,"woken":[[txn,res,mode],...]}`；
- `STATE <resource>`：输出该资源当前持有集合与等待队列快照 `{"op":"state","res":"R","holders":[[txn,mode],...],"waiters":[[txn,mode,is_upgrade],...]}`。

非法输入退出码 `1` 并打印 `{"error":"INVALID"}`；命令行用法错误退出码 `2`。

## 性能与并发压测要求

- `./lockmgr bench`：8 个真实并发线程合计执行 50,000 次跨库表页行加锁、锁升级与冲突回滚（含故意构造的 3/4 节点死锁环与高争用热点写锁），要求 `ok == true`、`compat_violations == 0`、`leaked_locks == 0`、`deadlocks_resolved > 0`、`write_grants > 0`、`seconds <= 0.65`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
