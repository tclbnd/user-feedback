# streamjson — 零依赖任意字节切分与断点续传 SSE / 严格 JSON 流式状态机解析引擎

## 概览

`streamjson` 是纯 Node.js ESM 实现的零外部依赖流式解析引擎，用于在不拼装整包、不依赖 `JSON.parse` 整体解析的前提下，按任意字节分片（含逐字节 1B 切分）增量解析 WHATWG Server-Sent Events（SSE）流与连续多对象 JSON（NDJSON / 拼接 JSON）流，严格校验 UTF-8 与 RFC 8259 语义（含同层重复对象键拦截与嵌套深度限制），并支持任意原始字节偏移处的状态机快照序列化与断流续传。

## 运行与测试

```bash
node bin/streamjson.mjs parse-sse <file.sse> [--chunk-sizes 1,3,7] [--max-depth 64] [--resume-at N]
node bin/streamjson.mjs parse-ndjson <file.ndjson> [--chunk-sizes 1,3,7] [--max-depth 64] [--resume-at N]
node bin/streamjson.mjs bench
node tests/test_basic.mjs
```

## 核心解析与校验规范

### 1. 严格增量 UTF-8 解码
- 按任意字节分片逐字节推进 UTF-8 状态机，正确拼接 1/2/3/4 字节码点；
- 严格拒绝以下非法字节序列（退出码 `1`，输出 `{"ok":false,"error":"INVALID"}`）：
  - 过长编码（overlong encoding，如 `0xC0 0xAF`、`0xE0 0x80 0xAF`、`0xF0 0x80 0x80 0xAF`）；
  - UTF-8 编码的 UTF-16 代理区码点（`U+D800..U+DFFF`，即 `0xED 0xA0..0xBF`）；
  - 超出 Unicode 最大范围 `U+10FFFF` 的码点；
  - 孤立续字节（`0x80..0xBF`）、非法首字节（`0xC0..0xC1`, `0xF5..0xFF`）及 EOF 处未补齐的截断多字节序列。

### 2. 严格增量 RFC 8259 JSON 状态机
- 支持所有 JSON 值类型：`object`、`array`、`string`、`number`、`true`、`false`、`null`；
- 字符串转义须完整支持 `\"`、`\\`、`\/`、`\\b`、`\\f`、`\\n`、`\\r`、`\\t` 与 `\\uXXXX`；
  - 连续高代理项（`U+D800..U+DBFF`）与低代理项（`U+DC00..U+DFFF`）须跨任意字节分片合并为真实 Unicode 标量码点；
  - 孤立高代理项、孤立低代理项、非法转义字符以及未转义控制字符（`0x00..0x1F`）一律判 `INVALID`；
- 数字须严格符合 RFC 8259：禁止前导零（如 `01`、`-01`）、孤立负号 `-`、尾随小数点 `1.`、缺少指数位 `1e` / `1e+`；
- **同层重复对象键拦截**：同一个 JSON 对象内部若出现两个解码后内容完全相同的键名，须立即判 `INVALID`；不同层级或不同对象的同名键合法；
- **嵌套深度限制（`--max-depth D`）**：默认 `D = 64`（允许正整数 `1..512`），容器（对象/数组）嵌套层数超过 `D` 须立即判 `INVALID`。

### 3. SSE 与 NDJSON 双流模式
- `parse-sse`：
  - 按字节流识别 `\r\n`、`\n`、`\r` 三种行尾（含 `\r` 与 `\n` 被拆在不同分片边界的情况）；
  - 以 `:` 开头的注释行直接忽略；
  - 识别 `event:`、`id:`、`data:` 字段（冒号后若紧跟单个空格 `0x20` 则仅去除这一个空格；忽略其他未知字段名）；
  - 同一事件内多条 `data:` 行按顺序以单个 `\n` 拼接；遇到空行或 EOF 结束当前事件：
    - 若事件不含 `data:` 行，忽略该空事件；
    - 若拼接后的 `data` 去除首尾空白后等于 `[DONE]`，标记 `done: true` 并结束流（不计入 `frames`，其后不再解析其他事件）；
    - 否则将该事件的 `data` 字节送入严格增量 JSON 状态机解析为一帧完整 JSON（要求恰好为一个完整 JSON 值且尾部仅允许空白）；
- `parse-ndjson`：
  - 支持多条 JSON 值顺序出现（以空白/换行分隔，或如 `{"a":1}{"b":2}` 紧邻对象/数组，亦支持跨多行格式化的 JSON 值），任意分片边界切分须产出与整块解析逐位一致的结果。

### 4. 任意偏移状态机快照与断点续传（`--resume-at N`）
- 当命令行传入 `--resume-at N`（非负整数，允许 `0..file_bytes`）时：
  - 流式引擎须先按当前 `--chunk-sizes` 消费到累计正好第 `N` 字节（可将覆盖偏移 `N` 的分片精确切开）；
  - 调用状态机快照导出为纯 JSON 字符串，销毁原解析器实例，再用该 JSON 快照重建全新解析器实例继续喂入剩余字节直至 EOF；
  - 无论 `N` 落在 UTF-8 多字节中间、`\uD83D\uDE00` 代理对中间、数字中间、`\r\n` 中间还是 SSE 字段名中间，最终输出结果须与未断流完整解析 100% 逐位一致。

### 5. 确定性统计与工具调用摘要
- 解析器在流式过程中同步统计：
  - `frames`：成功解析的顶层 JSON 帧总数；
  - `events`：增量结构事件总数（每个 `start_object`、`end_object`、`start_array`、`end_array`、`key` 及标量值 `string`/`number`/`bool`/`null` 各计 `1`）；
  - `strings`、`numbers`、`objects`、`arrays`：对应节点总数；
  - `max_depth_seen`：观测到的最大容器嵌套深度；
  - `done`：SSE 模式下是否遇到 `[DONE]` 终止标记（NDJSON 恒为 `false`）；
  - `checksum`：对全部增量结构事件序列（按 `(event_type, value_repr)` 依次更新）计算的 64 位 FNV-1a 十六进制小写摘要，确保任意字节切分与断点恢复下严格一致。

## 命令行输出与错误处理

1. `parse-sse` / `parse-ndjson` 成功退出码 `0`，输出单行 JSON：
   `{"op":"parse-sse","ok":true,"frames":F,"events":E,"strings":S,"numbers":N,"objects":O,"arrays":A,"max_depth_seen":MD,"done":D,"resumed":R,"checksum":"<16位小写hex>"}`
2. `bench` 成功退出码 `0`，输出单行 JSON：
   `{"ok":true,"frames":1500,"invariance_ok":true,"resume_ok":true,"rejected_malformed":12,"checksum":"<16位小写hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`frames == 1500`、`invariance_ok == true`、`resume_ok == true`、`rejected_malformed == 12`、连续执行 `checksum` 一致、`seconds <= 0.45`、峰值 RSS `<= 128 MiB`。
3. 任何非法参数、多余参数、缺失文件、非法 `--chunk-sizes` / `--max-depth` / `--resume-at` 或流校验失败：退出码 `1`，输出 `{"ok":false,"error":"INVALID"}`。
