# rpcstream

C11/POSIX 命令行工具。输入是模型网关的多路二进制帧序列，输出是可见文本、思考片段、JSON-RPC 请求与流结束事件。构建需要 C 编译器和 Make，测试需要 Python 3。

## 构建与命令

- `make all` 构建发布版。
- `make test` 运行基础测试。
- `make bench` 运行 32 MiB 标准回放。
- `make asan` 分别运行发布版与启用 AddressSanitizer、UndefinedBehaviorSanitizer 的版本，对比正常流、交错流与小块切分流。
- `make clean` 清理编译产物。

## CLI

```text
./rpcstream [--chunk-spec SPEC] [--stats] [INPUT]
./rpcstream gen <out.mux> <mb> <seed>
./rpcstream bench
```

省略 `INPUT` 或传 `-` 时从标准输入读取，其他值表示文件路径。默认块长为 65,536 字节。块长规格支持正整数、`rand:<seed>:<max>` 和 `file:<path>`。随机规格用无符号 64 位十进制种子，块长取 1 至上限。文件规格按空白分隔正整数，末尾回到开头。各块长上限为 16 MiB。

`gen` 按种子生成可复现的交错流，写入指定文件，成功时没有标准输出。大小参数为 1 至 4096，单位 MiB。文件可能略大于指定体积，用于容纳末尾完整帧组和流结束帧。

## 输入协议

每帧由 8 字节头和头中声明长度的负载组成。多字节整数均为大端。

| 字节偏移 | 说明 |
| --- | --- |
| 0–1 | 流编号 `stream_id`，取值 0 至 65535 |
| 2 | 帧类型，1 为文本，2 为 JSON-RPC，3 为流结束 |
| 3 | 标志，位 0 为消息结束 `END_MSG`，其余位保留并须为零 |
| 4–7 | 无符号负载长度，最大 1 MiB |

同一流的文本与 RPC 各自以同类型的 `END_MSG` 为消息边界。流结束帧的负载长度为零。收到流结束后可以重新使用该流编号。

文本中的 `<think>` 进入思考区，`</think>` 退出思考区，标签本身不出现在内容里。标签可以跨文本帧及读取边界，思考区可延续到下一条文本消息。文本消息结束时，未匹配完整的标签片段按文本输出。UTF-8 字符可跨文本帧及读取边界，非法序列和消息边界处未完成的字符用 U+FFFD 替换。

每条 RPC 消息最大 1 MiB，须是一个 UTF-8 JSON 对象，`jsonrpc` 为字符串 `"2.0"`，`method` 为字符串。根容器计入深度，总嵌套最多 64 层。字符串转义、代理对、控制字符、数字语法及根对象后的内容均按 JSON 约束校验。可选的 `params` 可以是任意 JSON 值。缺省参数按 `null` 计算摘要。摘要使用 64 位 FNV-1a，输入为参数值的原始字节，忽略字符串以外的空格、制表符、回车和换行，保留字符串里的空白与转义以及键、元素的顺序。重复的顶层同名字段以最后一次为准。

## 输出

解析时标准输出每行一个 JSON 对象，按输入中消息完成与流结束的顺序输出。文本消息将相邻同类型内容合并，空片段不生成事件。

| 事件 | 字段 |
| --- | --- |
| 普通文本 | `stream`、`type="text"`、`content` |
| 思考文本 | `stream`、`type="think"`、`content` |
| RPC | `stream`、`type="rpc"`、`method`、`params_hash`（16 位小写十六进制） |
| 流结束 | `stream`、`type="eof"` |
| 协议错误 | `stream`、`type="error"`、`code` |

遇到协议错误时停止并退出 1，已经输出的行保留。错误码包括 `TRUNCATED_FRAME`、`INVALID_FRAME_TYPE`、`INVALID_FLAGS`、`FRAME_TOO_LARGE`、`INVALID_EOF`、`MSG_TOO_LARGE`、`INVALID_JSONRPC`、`UNCLOSED_THINK` 和 `INCOMPLETE_RPC`。截断帧不足两个头字节时，错误中的流编号为 0。流结束或输入结束时，未关闭的思考区和未结束的 RPC 会触发协议错误。同一流同时满足两种情况时优先报告思考区，输入结束涉及多条未完成流时报告最小流编号。未到消息结束的普通文本不生成事件。参数用法或 I/O 错误退出 2，成功退出 0。

`--stats` 将统计对象单独写到标准错误。字段为 `seconds`（秒）、`max_rss`（字节）、`input_bytes`、`frames`、`events`、`text`、`think`、`rpc`、`eof`。事件计数统计成功事件。

`bench` 自行生成约 32 MiB 的输入并解析到空输出设备，把单行统计 JSON 写到标准输出。计时覆盖解析和事件输出，从数据生成完成后开始。统计对象另含 `mb_s`，以 MiB/s 计。

## 指标要求

- 相同输入在不同读取块长下产生相同的事件与诊断，流之间保持隔离。
- 合法的跨帧标签、UTF-8 字符与 RPC 消息可以完整解析。异常帧、超深 JSON 或非法 JSON-RPC 返回对应的错误码。
- 标准回放吞吐至少 80 MiB/s，峰值 RSS 至多 16 MiB。发布版与带原生诊断的构建运行合法流时均无错误。
