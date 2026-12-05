# grpcretry · gRPC 重试与 hedging 调度模拟

依据 gRFC A6 的 Retry Policy、Hedging Policy、Throttling、Pushback 各节及 gRPC 文档 Status Codes。

## 命令行

```bash
python3 -B grpcretry_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空 `name`、`config` 与非空 `rpcs`。`config` 可含 `retryPolicy` 或 `hedgingPolicy`（至多其一）、`retryThrottling`，及自定义 `jitterFactor`（取值 (0, 1]，默认 `1`）。
- `retryPolicy` 含 `maxAttempts`、`initialBackoff`、`maxBackoff`、`backoffMultiplier` 与非空 `retryableStatusCodes`；`hedgingPolicy` 含 `maxAttempts`、`hedgingDelay`（默认 `"0s"`）与 `nonFatalStatusCodes`（默认 `[]`）。
- 时长为 `"<秒>s"` 字符串，至多 3 位小数；状态码写名称（大小写不敏感）或 0–16 整数；`maxAttempts` 为大于 1 整数。
- `retryThrottling` 含 `maxTokens`（1–1000 整数）与 `tokenRatio`（正数，截取 3 位小数）。
- `rpcs` 每项含唯一 `id`、非负整数毫秒 `start` 与非空 `attempts` 脚本：第 n 项为第 n 次尝试的响应 `{status, latency, pushback}`，`latency` 为非负整数毫秒，`pushback` 为 `grpc-retry-pushback-ms` 原始字符串，默认 `null`。脚本不够用属非法输入。

## 调度口径

- `maxAttempts` 超过 5 按 5 计。退避延迟取 `floor(当前退避 × jitterFactor)` 毫秒，当前退避自 `initialBackoff` 起按 `backoffMultiplier` 倍增、封顶 `maxBackoff`；合法 pushback 覆写下次延迟并使退避回到 `initialBackoff`，负值 pushback（如 `"-1"`）立即以 `PUSHBACK_STOP` 结束、不再重试；无法解析的 pushback 视为未携带。
- Hedging 按 `hedgingDelay` 固定节奏发出副本，只要上一尝试仍在途且未被阻断：任一尝试 `OK` 即提交并取消其余在途尝试（`CANCELLED`）；致命状态（不在 `nonFatalStatusCodes` 中）立即以 `FATAL_STATUS` 提交；非致命失败或任意 pushback 停止后续 hedge，待在途尝试全部落定后以 `ATTEMPTS_EXHAUSTED` 结束，`status`/`committed` 取第一个阻断尝试，`end` 取最后落定时刻。`hedgingDelay` 为 `"0s"` 时同一毫秒内连续派发，但同一毫秒仍先处理响应再派发，因此即时失败会阻断后续零延迟副本。
- 全部 RPC 共用一个令牌桶，初始满桶：仅在 RPC 终态结算一次——失败扣 1 枚、成功加 `tokenRatio` 枚并封顶 `maxTokens`，允许为负；被限流的 RPC 不改动令牌桶。限流只检查每个 RPC 的首个尝试，桶内无令牌时该 RPC 立即以 `UNAVAILABLE`/`THROTTLED` 结束（`committed` 为 0、无尝试记录），已接纳 RPC 的重试与 hedge 永不被限流。
- 同一毫秒先处理全部响应再发出全部尝试，两个阶段内部按 `rpcs` 下标、尝试序号排序。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, rpcs, tokens}`，无效时 `rpcs` 为 `null`；`tokens` 为最终令牌数，未配置限流为 `null`。
- `rpcs[i]` 为 `{id, policy, status, reason, committed: int, end: int, attempts}`：`policy` 取 `retry`、`hedging`、`none`，`status` 用大写名，`reason` 取 `SUCCESS`、`FATAL_STATUS`、`ATTEMPTS_EXHAUSTED`、`THROTTLED`、`PUSHBACK_STOP`；`committed`、`end` 为提交的尝试序号与时刻。
- `attempts` 按发出顺序每项 `{n, start, end, outcome, tokens}`；被取消的尝试 `outcome` 为 `CANCELLED`、`end` 为取消时刻、`tokens` 为 `null`，其余 `tokens` 为处理响应后的令牌数。
