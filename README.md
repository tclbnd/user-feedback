# chunkstream

单遍流式 HTTP/1.1 Chunked + SSE/二进制附件混合协议解析器（C11，无第三方依赖）。

## 构建与命令
- `make`：编译发布版 `chunkstream`
- `make asan`：以 AddressSanitizer 与 UndefinedBehaviorSanitizer 编译 `chunkstream_asan` 并运行诊断自检
- `make test`：编译并运行基础单元测试
- `make bench`：生成 32 MiB 混合分块流并报告吞吐与峰值驻留内存

## CLI
- `chunkstream [--chunk-spec SPEC] [--stats] [INPUT]`
  - 省略 `INPUT` 时从 stdin 读取；`SPEC` 可为 `N`（固定读取块长 `1..16777216`）、`rand:SEED:MAX`（按 LCG 随机读取 `1..MAX` 字节）或 `file:PATH`（循环读取文件中空白分隔的块长）；非法参数退出码 `2`。
  - 合法流退出码 `0`，stdout 每行输出一个紧凑 JSON 事件；非法流输出错误事件后退出码 `1`。
  - `--stats` 在 stderr 输出一行 JSON：`{"events":E,"blobs":B,"decoded_bytes":D,"seconds":T,"max_rss":R}`。
- `chunkstream gen <out.http> <mb> <seed>`：生成约 `<mb>` MiB 的合法分块混合流。
- `chunkstream bench`：生成 32 MiB 基准流并解析，输出吞吐 `mb_s`、耗时 `seconds` 与 `max_rss`。

## 协议与输出规范
1. **外层 HTTP/1.1 Chunked**：
   - 块头为 1–8 位十六进制长度（大小写均可，允许 `;ext...` 扩展，无前导空格、`0x` 或负号，单块 `<= 16 MiB`）+ `\r\n`，后接精确长度字节体 + `\r\n`。
   - 终止块为全零十六进制长度（如 `0`、`000`）+ 可选扩展 + `\r\n`，后接 0 个或多个 Trailer 行（`Name: Value\r\n`，Name 非空且无空白/冒号），以空行 `\r\n` 结束，之后不得有尾随字节。
   - 每个 Trailer 输出 `{"type":"trailer","name":N,"value":V}`，其中 `N` 转为 ASCII 小写，`V` 去除首尾空格与制表符。
2. **内层 SSE 与内嵌二进制附件**：
   - 行分隔符遵循 `\r\n`、`\n` 或单独 `\r`（`\r\n` 跨任意切分仍视为单个换行）。
   - 以 `:` 开头的注释行忽略；字段行按首个 `:` 拆分，冒号后最多剥离 **1 个** 空格 `0x20`（其余前导空格保留）；无冒号行视作值为空的字段名。
   - `event` 更新当前事件类型（默认 `"message"`）；`id` 更新持久事件 ID（值不含 `\0` 时生效，跨事件保留，默认 `""`）；`data` 追加到当前事件数据缓冲区（多行以 `\n` 连接，单事件累计不超过 `1 MiB`）。
   - 空行派发：仅当本事件收到过至少一条 `data` 字段时，输出 `{"type":"sse","event":E,"id":ID,"data":D}` 并清空 `data`、重置 `event="message"`（**不清空** `id`）；否则仅重置 `event="message"`。
   - 二进制附件切换：`binary: <boundary>`（非空 boundary，长度 1..128）之后紧接的原始字节进入二进制流模式，直到精确匹配结束标记 `\r\n--<boundary>--\r\n`（若附件体长度为 0，则直接匹配 `--<boundary>--\r\n`）。匹配成功后输出 `{"type":"blob","boundary":B,"bytes":N,"hash":"<16hex>"}`（附件体的 FNV-1a 64-bit 哈希，初始 `0xcbf29ce484222325`，素数 `0x100000001b3`），随后恢复 SSE 行解析。未闭合即到达外层结束报错 `UNCLOSED_BLOB`。
   - UTF-8 规范：SSE 文本字段（`event`/`id`/`data`）的非法 UTF-8 按最大非法子序列替换为 `U+FFFD`（与 Python `bytes.decode("utf-8","replace")` 一致）；跨块边界的合法多字节字符不得损坏。JSON 字符串仅转义 `"`、`\` 和 `0x00..0x1F`（`\b\f\n\r\t` 及 `\u00xx`），合法非 ASCII UTF-8 原样输出。
   - **任意切分等价性**：同一输入在任意 `--chunk-spec` 切分下，stdout 输出必须逐字节完全一致。

## 指标要求
- 任意切分逐字节等价，全部畸形分块/未闭合附件/尾随数据返回错误 JSON 与退出码 1；
- 32 MiB 基准流解码吞吐 `>= 80 MB/s`、峰值驻留内存 `<= 16 MiB`；
- `make asan` 零内存错误与未定义行为报告。
