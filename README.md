# hitlgate · 业务审批回放

人工确认参考 MCP Tools，参数摘要采用 RFC 8785（JCS）与 SHA-256，路径术语参考 POSIX。

## 命令行

```bash
python3 -B hitlgate_check.py <case.json> [case.json ...]
```

stdout 为按输入顺序排列的 JSON 数组。无参数退出 `2`，文件、JSON 或 Schema 有误退出 `1`，其余退出 `0`。

## 输入

- 文档 `{name, tools, policies?, events}`
- 工具配置 `{risk, path_arg?, url_arg?}`，风险 `low | medium | high | critical`
- 策略 `{id, tool?, action, risk?, path_prefix?, domain?}`，动作 `allow | require_approval | deny`
- 事件共用 `{t, type}`，时间单位为秒。
- `call {id, session, tool, args, ticket?}`、`batch {session, calls}`（子项省略 `session`）
- `approve {ticket, call, scope, ttl_s, path_prefix?, parent?}`、`revoke {ticket? | session?}`
- 审批范围 `once | session | path_prefix`

## 输出

- 报告 `{file, name, valid, error, results, tickets}`，输入无效时后两项为 `null`。
- 裁决项 `{event, id, decision, code, policy, ticket}`，裁决 `ALLOW | BLOCKED | DENY | PENDING`
- 批量 `{event, blocked, results}`、签发 `{event, ticket, args_hash, expires_at, active}`、撤销 `{event, revoked}`
- 票据 `{ticket, scope, session, tool, expires_at, status}`，状态 `active | consumed | expired | revoked`
- `args_hash` 为小写十六进制。票据及撤销回执按签发顺序列出。

## 错误码

`APPROVAL_REQUIRED, ARG_TAMPERED, BATCH_BLOCKED, PATH_TRAVERSAL, POLICY_DENIED, TICKET_CONSUMED,`
`TICKET_EXPIRED, TICKET_REVOKED, TICKET_SCOPE_MISMATCH, TICKET_UNKNOWN, UNKNOWN_TOOL`
