# lockmgr · 多粒度锁管理回放

依据 Gray 等《Granularity of Locks and Degrees of Consistency in a Shared Data Base》（1976）§3 的模式、兼容矩阵与加锁协议，等待图与死锁处理见 Gray & Reuter《Transaction Processing》§7.11–§7.12。

## 命令行

```bash
python3 -B lockmgr_check.py <case1.json> [case2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组；无参数退出 `2`，全部合法退出 `0`，任一文件不可读、非 JSON 或结构无效退出 `1`。

## 输入

- 顶层 `name` 为非空字符串，`events` 为非空数组（至多 10000 项），按序回放。
- 事件为 `{op, tx, res, mode}`：`op` 取 `lock`、`commit`、`rollback`，`tx` 为正整数；`res`、`mode` 仅 `lock` 携带，其他字段一律无效。
- `res` 形如 `db`、`db/table`、`db/table/row`，各段匹配 `[A-Za-z0-9_]+`；`mode` 取 `IS`、`IX`、`S`、`SIX`、`X`，行级只接受 `S`、`X`。

## 约定

- 已持有锁的事务再次请求时，目标模式取两者的最小上界；转换请求排在已有转换请求之后、全部新请求之前，队列其余部分按到达顺序。
- 每次进入等待都检测死锁；牺牲者取环上获得行级 `X` 锁最少的事务，并列取 `tx` 最大者，回滚后立即唤醒可授予的等待者。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`results`、`locks`、`txs`、`deadlocks`；输入无效时 `error` 非空，后四项为 `null`。
- `results` 与事件一一对应，项为 `{op, tx, code, aborted, granted}`；`code` 取 `GRANTED`、`WAITING`、`INTENTION_MISSING`、`DEADLOCK_VICTIM`、`TX_ENDED`、`TX_WAITING`、`COMMITTED`、`ROLLED_BACK`。
- `aborted` 为本事件内回滚的牺牲者 `tx`，按回滚先后；`granted` 为本事件唤醒的 `{tx, res, mode}`，按 `res` 码点升序、同资源按队列顺序。
- `locks` 只列有持有者或等待者的资源，按 `res` 码点升序，项为 `{res, holders, waiting}`；`holders` 项 `{tx, mode}` 按 `tx` 升序，`waiting` 项 `{tx, mode, upgrade}` 按队列顺序，`mode` 为目标模式。
- `txs` 按 `tx` 升序，项为 `{tx, state, modified}`；`state` 取 `active`、`waiting`、`committed`、`aborted`，`modified` 为累计获得的行级 `X` 锁数。
- `deadlocks` 按发生顺序，项为 `{event, cycle, victim}`；`event` 为事件下标（从 0 起），`cycle` 为选择牺牲者时等待图中与该阻塞事务互相可达的全部 `tx`（升序，含其自身）。
