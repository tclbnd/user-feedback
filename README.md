# mvccsnap

`python3 -B mvccsnap_check.py <input.json> [input.json ...]`
全有效退出 0，文件、JSON 或 Schema 错误退出 1，无参退出 2。

## 输入

`{name:str,operations:Op[]}`，名称和操作列表非空。
`T={id:str,xmin:int,xmax:int=0,cmin:int=0,cmax:int=0,lock_only:bool=false}`。
`clog={十进制xid:"committed"|"aborted"}={}`。xid 为正整数，1、2 视为已提交。xip∈[xmin,xmax)。
`visible:{op,snapshot:{xmin:int,xmax:int,xip:int[]=[]},clog,tuples:T[],current?:C}`。
`C={xid:int,subxids:int[]=[],aborted_subxids:int[]=[],cid:int=0}`。
`schedule:{op,isolation:"read_committed"|"repeatable_read"="read_committed",first_xid:int=100,rows:{str:str}={},steps:Step[]}`。
`Step={tx:str,action:str}`。begin 可覆盖 isolation，read/delete 带 key，insert/update 带 key/value。
savepoint/release/rollback_to 带 name，commit/rollback 无附加字段。
`vacuum:{op,next_xid:int,running:int[]=[],snapshot_xmins:int[]=[],clog,freeze_min_age:int=50,tuples:T[]}`。

## 输出

参数序数组（file 为文件名） `[{file:str,name:str,valid:bool,error:str|null,results:Result[]|null}]`。
`Result={op:str,ok:bool,error_code:str|null,…}`。visible 输出 `visible:str[]`，保留输入次序。
schedule 输出 `steps:[{tx,action,ok,error_code,value}],final_rows:{str:str},tuples:[{key,value,xmin,xmax,cmin,cmax}],next_xid:int`。
步骤 value 为分配的 xid、读值、影响行数、"committed"、"rolled_back" 或 null。
步骤错误码 `SERIALIZATION_FAILURE,LOCK_NOT_AVAILABLE,UNIQUE_VIOLATION,IN_FAILED_TRANSACTION,NO_SUCH_SAVEPOINT`。
vacuum 输出 `oldest_xmin:int,freeze_limit:int` 与 `removable,recently_dead,live,in_progress,frozen` 五个顺序 ID 列表。

## 回放口径

普通 xid 从 3 起，分配给事务及 savepoint/rollback_to。初始行 xid=2，按键序载入，版本按生成序保留。
数据语句从命令号 0 计数，`xmax=0` 代表无删除，锁冲突按立即失败模拟。事务标签唯一。
清理使用最老活跃或保留快照的 xmin（默认 next_xid），冻结线为 max(3, oldest_xmin − freeze_min_age)。

## 规范

PostgreSQL 18 §9.28（pg_snapshot）、§13.2、§24.1.2/.5，及 heapam_visibility.c。
