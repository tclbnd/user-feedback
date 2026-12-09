# ssejson

多通道 SSE（`text/event-stream`）流式推理思考块（`<think>`）与工具调用（`<tool_call>`）任意切分解析状态机（C11）。

## 命令入口

```bash
make all
make test
make asan
./ssejson parse <file.sse> [chunk_size]
./ssejson bench
```

`chunk_size` 为每次喂入状态机的字节块大小（默认 `0` 表示整块或 4096B；支持 `1`, `2`, `3`, `7`, `13` 等任意正整数，用于验证任意字节切分严格等价）。

## 协议与状态机规范

### 1. SSE 帧层规范

- 若流开头存在 UTF-8 BOM（`0xEF 0xBB 0xBF`），须静默跳过（跨分片拆分亦须识别）；
- 行尾支持 `\r\n`、`\n`、`\r` 三种形式；当 `\r` 与 `\n` 被分片边界分开时必须合并为单个行尾，绝不可误判为空行而提前派发事件；
- 以 `:` 开头的注释行直接忽略；
- 字段行格式为 `field:value`（仅剥离冒号后的**第一个**可选空格 `0x20`，保留后续空格）；
  - `event:` 指定当前事件类型（默认 `"message"`）；
  - `id:` 记录事件 ID（若不含 NUL）；
  - `data:` 累加到当前事件的 data 缓冲，多行 `data:` 之间以单个 `\n` 拼接；
- 遇到空行时派发当前事件（仅当收集到至少一行 `data:` 时派发，并重置事件缓冲）；单事件 data 超过 `65536` 字节时丢弃该事件、计入 `errors += 1` 并在下一空行后恢复；
- `data` 为 `[DONE]` 时标记流结束统计（若通道存在未闭合 `<think>`/`<tool_call>` 计入 `errors` 并重置通道状态）；后续若仍有新事件可继续解析。

### 2. 多通道增量内容规范

每个有效 `data` 为一行 JSON 对象：`{"ch": <0..31>, "delta": "<json-escaped-text>"}`：
- 若 `data` 非合法 JSON、缺少有效 `ch`（`0..31`）或 `delta` 字段，计入 `errors += 1` 并跳过该事件继续后续解析；
- 按 `ch` 独立维护 32 路增量文本解析状态机（各通道交错推送互不干扰），解码 JSON 字符串转义（`\"`, `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t`, `\uXXXX` ASCII/UTF-8 编码）；
- 每通道内部文本解析三种区间：
  1. **普通文本（`TEXT`）**：累加到 `text_bytes` 与 `text_digest`；
  2. **思考块（`<think>...</think>`）**：进入思考态后，内部所有字符（即便包含字面 `<tool_call ...>` 示例）一律按思考内容累加到 `think_bytes` 与 `think_digest`，直到遇到完整 `</think>` 才返回 `TEXT`；
  3. **工具调用块（`<tool_call id="..." name="...">JSON</tool_call>`）**：
     - 起始标签属性解析须感知双引号边界（属性值内允许出现 `>` 或空格，不得提前结束起始标签）；标签可被任意字节切分；
     - 进入工具体后必须按 **JSON 字符串词法** 跟踪是否在引号内与反斜杠转义状态：处于 JSON 双引号字符串内部时出现的 `</tool_call>` 字面文本不得提前闭合工具调用！
     - 仅在 JSON 字符串外部匹配到 `</tool_call>` 时才完成一条工具调用，计入 `tool_calls += 1` 并把 `(ch, id, name, payload)` 喂入 `tool_digest`；
     - 若流结束（EOF 或 `[DONE]`）时通道仍停留在未闭合标签、未闭合 `<think>` 或未闭合 `<tool_call>`，每个未闭合通道计入 `errors += 1`。

### 3. 输出格式与性能目标

- `./ssejson parse <file.sse> [chunk_size]` 输出 JSON：
  ```json
  {"ok":true,"events":E,"tool_calls":C,"text_bytes":T,"think_bytes":K,"errors":R,"text_digest":"<16hex>","think_digest":"<16hex>","tool_digest":"<16hex>"}
  ```
- `./ssejson bench`：流式处理 `>= 32 MiB` 多通道混合 SSE 流，解码吞吐 `>= 140 MiB/s`、峰值驻留内存 `<= 12 MiB`。
