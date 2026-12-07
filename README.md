# agentocc · 共享黑板

## CLI

```sh
python3 -B agentocc_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为报告数组，顺序同参数。全有效退出 0，文件、JSON 或 Schema 错误退出 1，无参数退出 2。

## 输入

- `{name,doc,operations}`，`name` 为非空字符串，`operations` 为非空数组，`doc` 为初始 JSON 对象，默认 `{}`，版本为 0。
- 操作共有 `op,agent,now`。 `agent` 为非空字符串，`now` 为非负、非递减的整数秒。只允许列出的字段，整数项排除布尔值。
- `ACQUIRE` 可带 `ttl`（正整数秒，默认 30），`RENEW` 带 `token` 并可带 `ttl`。
- `RELEASE` 带 `token`。 `TRANSFER` 带 `token,to` 并可带 `ttl`，用于交接：持有者把租约转给 `to`，全局递增分配新 token，旧 token 立即失效。
- `WRITE` 带 `token,base_version,doc`，可带布尔值 `merge`（默认 true）。
- `token` 为正整数，`base_version` 为非负整数，写入的 `doc` 为编辑后的完整 JSON 对象。

## 参数口径

- 租约有效期为半开区间 `[now,now+ttl)`，到点即失效，至多一份有效租约。成功获取、交接时全局递增分配 token，从 1 起。
- 持有者由代理与 token 共同标识。小于已分配最大 token 的请求返回 `STALE_FENCING_TOKEN`，先于持有者身份校验，资源端据此挡住旧租约的残留写入。
- 同版本写入取新文档。`base_version` 高于当前版本返回 `BAD_VERSION`；其余旧版本在 `merge=false` 时返回 `VERSION_CONFLICT`，否则以历史快照为基线递归三路合并。冲突时保留原文档，成功写入增加一个版本。
- 合并按 RFC 7396 语义递归进入嵌套对象，数组与标量整体比较；任一侧删除（null）与另一侧的修改互可合并，两侧改成不同值才冲突。
- 冲突位置以 RFC 6901 JSON Pointer 标出（`~` 转义为 `~0`、`/` 转义为 `~1`），去重并按字典序升序返回，协作者按指针回到文档对应位置人工裁定。
- 比较使用 JSON 值语义，布尔与数字不同。对象成员缺失与 null 独立。

## 输出

- 报告 `{file,name,valid:bool,error:str|null,results,lease,fencing_token,version,doc}`，无效时后五项为 null。
- `results` 同操作顺序，项为 `{op,ok:bool,code,token,expires,version,conflicts}`。
- `OK,MERGED` 的 `ok=true`。 `token,expires` 仅获取、续期或交接成功时返回，`version` 仅写成功时返回。
- `conflicts` 仅冲突时返回去重升序的 JSON Pointer 列表，其余不适用项为 null。
- 拒绝码 `LEASE_HELD,NO_LEASE,NOT_HOLDER,STALE_FENCING_TOKEN,BAD_VERSION,VERSION_CONFLICT,CONFLICT`。
- `lease` 为最后时点有效的 `{agent,token:int,expires:int}` 或 null。 `fencing_token` 是已分配最大值（初始 0），`version,doc` 为最终状态。
- 回放接口保持不变：协作服务仍通过 `evaluate_case`（或 `python3 -B agentocc_check.py`）按序重放操作数组，读取逐操作结果与最终租约、版本、文档快照；`three_way_merge` 同样保留原签名并可单独调用。

依据 Kleppmann《[How to do distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)》、RFC 6901 §3、RFC 7396 §2。
