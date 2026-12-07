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
- `RELEASE` 带 `token`。 `WRITE` 带 `token,base_version,doc`，可带布尔值 `merge`（默认 true）。
- `token` 为正整数，`base_version` 为非负整数，写入的 `doc` 为编辑后的完整 JSON 对象。

## 参数口径

- 租约有效期为 `[now,now+ttl)`，至多一份有效租约。成功获取时全局递增分配 token，从 1 起。
- 持有者由代理与 token 共同标识。小于已分配最大 token 的写入返回 `STALE_FENCING_TOKEN`。
- 同版本写入取新文档。未来版本无效，旧版本须允许合并才以历史快照为基线递归三路合并。冲突时保留原文档，成功写入增加一个版本。
- 比较使用 JSON 值语义，布尔与数字不同。对象成员缺失与 null 独立。

## 输出

- 报告 `{file,name,valid:bool,error:str|null,results,lease,fencing_token,version,doc}`，无效时后五项为 null。
- `results` 同操作顺序，项为 `{op,ok:bool,code,token,expires,version,conflicts}`。
- `OK,MERGED` 的 `ok=true`。 `token,expires` 仅获取或续期成功时返回，`version` 仅写成功时返回。
- `conflicts` 仅冲突时返回去重升序的 JSON Pointer 列表，其余不适用项为 null。
- 拒绝码 `LEASE_HELD,NO_LEASE,NOT_HOLDER,STALE_FENCING_TOKEN,BAD_VERSION,VERSION_CONFLICT,CONFLICT`。
- `lease` 为最后时点有效的 `{agent,token:int,expires:int}` 或 null。 `fencing_token` 是已分配最大值（初始 0），`version,doc` 为最终状态。

依据 Kleppmann《[How to do distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)》、RFC 6901 §3、RFC 7396 §2。
