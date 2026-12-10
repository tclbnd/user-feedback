# http2frame

多路复用 HTTP/2 二进制分帧（RFC 7540）、HPACK 静态/动态表压缩（RFC 7541）与任意字节切分增量解析状态机（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./http2frame encode <script.txt> <out.h2bin>
./http2frame parse <in.h2bin> <chunk_spec>
./http2frame bench
```

## 帧流脚本格式（`encode`）

每行一条指令（忽略空行与 `#` 注释）：
- `SETTINGS <id> <val>`（`1`=HEADER_TABLE_SIZE、`4`=INITIAL_WINDOW_SIZE、`5`=MAX_FRAME_SIZE；生成带连接前导后的 SETTINGS 帧）
- `HEADERS <stream_id> <end_stream:0|1> <max_frag_bytes> <k1=v1;k2=v2;...>`：以 HPACK（RFC 7541 61 项静态表 + FIFO 动态表，非哈夫曼 `H=0` 字面串）编码请求头，若块字节数超过 `max_frag_bytes`（`>0`）则自动拆分为 `HEADERS` + 若干 `CONTINUATION` 帧；
- `DATA <stream_id> <end_stream:0|1> <pad_len> <ascii_payload>`：发送数据帧（`pad_len > 0` 时设置 `PADDED` 标志并附加填充字节）；
- `WINDOW_UPDATE <stream_id> <increment>`（`stream_id=0` 为连接级窗口，否则为流级窗口）；
- `RST_STREAM <stream_id> <err_code>`；
- `PING <ack:0|1> <8_ascii_chars>`；
- `GOAWAY <last_stream_id> <err_code>`。

`./http2frame encode <script.txt> <out.h2bin>` 写出带 24 字节客户端前导 `"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"` 的二进制帧流并输出：`{"op":"encode","frames":F,"bytes":B}`。

## 任意字节切分流式解析（`parse`）

`./http2frame parse <in.h2bin> <chunk_spec>` 按 `<chunk_spec>`（`full`、正整数如 `1`/`3`/`13` 或逗号分隔正整数序列如 `1,2,5,13` 循环切片）向增量状态机逐块喂入字节，严格执行：

1. **前导与帧头校验**：校验 24 字节连接前导、9 字节帧头、帧长不超过当前 `MAX_FRAME_SIZE`、`PADDED` 填充长度不越界、`SETTINGS`/`PING`/`RST_STREAM`/`WINDOW_UPDATE`/`GOAWAY` 固定长度与流 ID 规则；
2. **跨帧 `CONTINUATION` 连续性**：收到不带 `END_HEADERS (0x4)` 的 `HEADERS` 后，后续必须连续收到同流 `CONTINUATION` 直至 `END_HEADERS`，期间插入任何其他帧或流结束未闭均报错 `PROTOCOL_ERROR`；
3. **HPACK 静态/动态表与前缀整数**：完整 61 项静态表 + `32 + name + value` 字节计量的 FIFO 动态表淘汰，支持块首 `0x20` 动态表容量更新（不超 `SETTINGS_HEADER_TABLE_SIZE`），拒绝越界索引、整数溢出、非法 `H=1` 与块尾截断（报 `COMPRESSION_ERROR`）；
4. **流状态机与流量控制**：客户端新建奇数流 ID 须严格递增；禁止在 `HALF_CLOSED_REMOTE`/`CLOSED` 流上发送 `DATA`/`HEADERS`（报 `STREAM_CLOSED`）；连接与流初始接收窗口为 `65535`，`DATA` 按整帧载荷（含填充）扣减窗口不得变负（`FLOW_CONTROL_ERROR`），`WINDOW_UPDATE` 增量为 `0` 报 `PROTOCOL_ERROR`、超 `2147483647` 报 `FLOW_CONTROL_ERROR`。

合法帧流输出单行 JSON：
`{"op":"parse","ok":true,"frames":F,"streams":S,"headers_decoded":H,"data_bytes":D,"dyn_table_size":T,"conn_window":W,"stream_hash":"<16位小写十六进制>"}`。
非法协议/压缩/流控/截断流退出码 `1` 并打印 `{"error":"<PROTOCOL_ERROR|COMPRESSION_ERROR|FLOW_CONTROL_ERROR|STREAM_CLOSED|FRAME_SIZE_ERROR|INVALID>"}`；参数错误退出码 `2`。

## 性能与质量要求

- `./http2frame bench`：编码并分别以整包、`13` 字节切片、`37` 字节切片三次流式解析 100,000 帧多路并发流（含 10,000 条动态表压缩请求头、`CONTINUATION` 拆片与窗口滚动更新），要求 `ok == true`、三种切片 `stream_hash` 逐位一致、`seconds <= 0.55`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
