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

## 语义

- 回放按事件顺序进行，只读审批记录：输出裁决与票据状态，不改动真实业务。
- 路径先按 POSIX 规范化（去掉空段与 `.`），拒绝相对路径、`..`、`%`、`\` 与 NUL，违者记 `PATH_TRAVERSAL`。
- `args_hash` 绑定规范化后的完整参数，参数顺序不影响摘要；`once` 与 `session` 均凭摘要核对。
- `once` 票据在首个放行的调用上兑现，之后记 `TICKET_CONSUMED`。
- `session` 票据在其会话、工具、参数摘要一致时可重复使用，状态保持 `active`。
- `path_prefix` 票据只核对路径是否落在前缀内，路径规范化后再比较。
- 票据先校验撤销、时效、会话/工具，再校验范围；`revoked` 优先于 `expired`。
- `batch` 全有或全无：任一子项非 `ALLOW`，原本可放行的子项改记 `BLOCKED / BATCH_BLOCKED`，且不消耗票据。
- `revoke` 按签发顺序回执，撤销父票据会级联撤销其子票据；只列出由本次撤销改变的票据。
- 票据状态在回放结束时结算；未被使用或撤销且已过有效期的票据记 `expired`。

## 错误码

`APPROVAL_REQUIRED, ARG_TAMPERED, BATCH_BLOCKED, PATH_TRAVERSAL, POLICY_DENIED, TICKET_CONSUMED,`
`TICKET_EXPIRED, TICKET_REVOKED, TICKET_SCOPE_MISMATCH, TICKET_UNKNOWN, UNKNOWN_TOOL`
