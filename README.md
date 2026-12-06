# loopguard · 工具调用回放

## CLI

```sh
python3 -B loopguard_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为报告数组，顺序同参数。全有效退出 0，文件、JSON 或 Schema 错误退出 1，无参数退出 2。

## 输入

- `{name,config,calls}`，`name` 为非空字符串，`calls` 为非空数组。
- `config` 中 `max_step_tokens,max_calls,max_total_tokens` 为正整数，`max_depth` 为非负整数。
- `spin_threshold` 为 ≥2 的整数，默认 3。 `pingpong_window` 为 ≥4 的偶数，默认 6。
- `readonly_tools,terminal_tools` 为互斥名单，元素为非空字符串，默认分别为 `[]` 和 `["final_answer"]`。
- 调用为 `{type,id,name,input,tokens,depth}`，`type` 为 `tool_use` 且可省略。 `id,name` 为非空字符串，ID 唯一，`input` 为对象。
- `tokens,depth` 是非负整数，`depth` 默认 0。整数项排除布尔值。

## 参数口径

- 调用签名为 `(name,input_hash)`。哈希为规范化 JSON 的 UTF-8 字节的 SHA-256 小写十六进制。
- 规范化按 UTF-16 码元键序紧凑编码，保留 Unicode，数值用最短往返表示，整数值浮点以整数表示。数值须有限。
- 循环窗口包含本次签名与已受理的非终止历史。 `spin_threshold` 度量重复，`pingpong_window` 度量两种签名交替。
- 只读结果按签名缓存，写调用成功使缓存失效。命中及终止调用不占配额，终止调用可在熔断后收尾。
- 总预算含本次计划消耗。循环及总预算拒绝触发熔断，单步和深度拒绝只作用于本次。

## 输出

- 报告 `{file,name,valid:bool,error:str|null,results,summary}`。无效报告的 `results,summary` 为 null。
- `results` 与调用同序，项为 `{id,name,decision,code,input_hash,calls_used,tokens_used}`。
- `decision` 为 `ALLOW/CACHED/DENY`，`code` 为拒绝码或 null，计数为处理后累计值。
- `summary` 含 `locked:bool,lock_code:str|null,calls_used:int,tokens_used:int,cache_hits:int,denied:int`。 `lock_code` 为首次熔断原因。
- 拒绝码 `SPIN_LOOP`、`PINGPONG_LOOP`、`CALL_BUDGET_EXCEEDED`、`TOKEN_BUDGET_EXCEEDED`、`CIRCUIT_OPEN`、`DEPTH_EXCEEDED`、`STEP_TOKENS_EXCEEDED`。

调用结构参照 Messages API 的工具使用文档。编码参照 [RFC 8785 §3.2](https://www.rfc-editor.org/rfc/rfc8785.html#section-3.2)。
