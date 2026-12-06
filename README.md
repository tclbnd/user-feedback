# toolidemp · 智能体工具调用幂等层

回放工具调用，判定执行、重放或拒收。幂等语义参考 IETF draft-ietf-httpapi-idempotency-key-header，指纹采用 RFC 8785（JCS）。

```bash
python3 -B toolidemp_check.py <case.json> [case2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组。无参数退出 `2`，全部文件合法退出 `0`，有文件不可读、非 JSON 或结构无效退出 `1`。事件错误单独记录。

## 输入

- 顶层只含 `name`、`max_entries`（正整数）、可选 `volatile_fields`（字符串数组，默认 `["trace_id"]`）、`tools`、`events`。
- `tools` 为 `{工具名: {mode, ttl}}`，`mode` 取 `readonly` 或 `mutating`，`ttl` 为正整数秒。事件按序回放，`at` 为非递减非负整数秒。
- `begin` 含唯一调用 `id`、`at`、`tenant`、`tool`、`args` 对象、`resources` 键数组。写调用必带 `key`，读调用不得带。参数须符合 JCS，含非有限数或超双精度范围的数时文件无效。
- `finish` 含调用 `id`、`at`、`status` 和可选 `result`。状态取 `ok`、`rejected`（确定性业务拒绝）或 `transient_error`（瞬态故障）。

## 回放

- 写条目按 `tenant` 与 `key` 定位，读条目按 `tenant`、工具与指纹定位。指纹为 `{"tool": 工具名, "args": 去掉顶层 volatile_fields 后的参数}` 的 JCS 文本按 UTF-8 计算的 SHA-256 小写十六进制。
- 指纹不符时报冲突；匹配时，在途报并发冲突，终态重放。瞬态故障释放条目，业务拒绝留作重放。条目从 `finish` 起满 `ttl` 即到期。
- 写调用以 `ok` 完成才计写入。`/` 分层资源的同键、祖先或后代被写入时，相关读结果从该读调用 `begin` 起失效，在途调用仍保留到完成。
- `max_entries` 限制在途与有效终态条目总数。满额时淘汰最近最少使用的终态条目（仅 `EXECUTE`、`REPLAY` 计使用），无可淘汰时报容量不足。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`events`、`versions`。文件无效时 `error` 非空，`events`、`versions` 为 `null`。
- `begin` 行为 `{id, op, decision, error, fingerprint, replay_of, evicted}`。`decision` 取 `EXECUTE`、`REPLAY` 或 `null`。`replay_of` 为原调用 `id` 或 `null`，`evicted` 为被淘汰的原调用 `id` 数组。
- `finish` 行为 `{id, op, error, stored, bumped}`。`stored` 表示结果是否留作重放，`bumped` 为升序去重后的写入键，`versions` 累计各键被直接写入的次数，键升序。
- 事件 `error` 取 `CONCURRENT_IN_FLIGHT`、`IDEMPOTENCY_FINGERPRINT_MISMATCH`、`CAPACITY_EXHAUSTED`、`UNKNOWN_CALL`（完成事件无在途调用）或 `null`。出错的 `begin` 行无决策。
