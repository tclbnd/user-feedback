# tlsrec

多连接 TLS 1.3 记录层与跨记录握手分片重组任意字节切分流式解析器（C11，无第三方依赖）。

## 命令入口

```bash
make all
./tlsrec parse <session.bin> [--chunk-size N] [--rand-chunk SEED MAX]
./tlsrec bench
make test
make asan
```

## 协议与状态机规范

### 1. 外层多路复用封装帧（大端序）

输入流由连续封装帧组成，每帧 8 字节头 + `chunk_len` 字节切片数据：
- `magic`（2B）：`"TL"`；
- `flags`（1B）：bit 0 (`0x01`) 表示该连接发送结束（EOF），其余高位须为 `0`；
- `reserved`（1B）：须为 `0`；
- `conn_id`（`uint16` 大端）：连接编号 `0..63`（超出 `0..63` 或外层魔数/保留位非法 → 外层帧错误，退出码 `1`）；
- `chunk_len`（`uint16` 大端）：紧随 `chunk_len` 字节送入连接 `conn_id` 的 TLS 记录层状态机。

无论文件以整块读取、`--chunk-size 1` 逐字节投递，还是 `--rand-chunk SEED MAX` 随机切分投递，输出的 NDJSON 事件流与进程退出码必须严格逐字节一致。

### 2. 内层 TLS 1.3 记录层规范（大端序，按连接独立状态）

每条记录为 5 字节头 + `rec_len` 字节负载：
- `content_type`（`uint8`）：仅允许 `20`（ChangeCipherSpec）、`21`（Alert）、`22`（Handshake）、`23`（ApplicationData）；其它 → `BAD_RECORD_TYPE`；
- `legacy_ver`（`uint16`）：仅允许 `0x0301` 或 `0x0303`；其它 → `BAD_VERSION`；
- `rec_len`（`uint16`）：最大 `16384`；超出 → `RECORD_OVERFLOW`；
- `content_type == 21` 或 `22` 且 `rec_len == 0` → `ZERO_LENGTH_RECORD`；
- **ChangeCipherSpec（`20`）**：`rec_len` 须为 `1` 且负载字节须为 `0x01`（否则 → `BAD_CCS`），发出：
  `{"conn":C,"type":"ccs"}`
- **Alert（`21`）**：若当前连接存在未闭合的握手消息 → `INTERLEAVED_HANDSHAKE`；`rec_len` 须为 `2` 且首字节 `level` 须为 `1` 或 `2`（否则 → `BAD_ALERT`），发出：
  `{"conn":C,"type":"alert","level":L,"desc":D}`
- **ApplicationData（`23`）**：若当前连接存在未闭合的握手消息 → `INTERLEAVED_HANDSHAKE`；流式计算 `rec_len` 字节的 64-bit FNV-1a 摘要，发出：
  `{"conn":C,"type":"app_data","bytes":N,"hash":"16hex"}`
- **Handshake（`22`）跨记录重组**：
  - 将 `content_type == 22` 的负载字节持续喂入该连接的握手消息重组器：单条记录可包含多条握手消息，单条握手消息也可跨越任意多条记录边界。
  - 每条握手消息为 4 字节头 `[msg_type:u8][msg_len:u24 BE]` + `msg_len` 字节消息体：
    - 允许的 `msg_type`：`1`（ClientHello）、`2`（ServerHello）、`8`（EncryptedExtensions）、`11`（Certificate）、`15`（CertificateVerify）、`20`（Finished）；其它 → `BAD_HANDSHAKE_TYPE`；
    - `msg_len > 65536` → `HANDSHAKE_OVERFLOW`；
    - **ClientHello（`1`）扩展表校验**：消息体依次为 `2B version (0x0303)` + `32B random` + `1B sid_len` + `sid` + `2B cs_len`（须为非零偶数）+ `cs` + `1B comp_len`（须为 `1` 且其后单字节须为 `0x00`）+ `comp` + `2B ext_total_len` + 扩展列表；
    - **ServerHello（`2`）扩展表校验**：消息体依次为 `2B version (0x0303)` + `32B random` + `1B sid_len` + `sid` + `2B cipher_suite` + `1B comp (0x00)` + `2B ext_total_len` + 扩展列表；
    - 扩展列表为连续 `[ext_type:u16 BE][ext_len:u16 BE][ext_data]`，必须恰好消耗完 `ext_total_len` 且正好到达消息体末尾（越界/截断/尾随/版本或压缩法非法 → `BAD_EXTENSIONS`）；同一条 Hello 消息内禁止出现重复 `ext_type`（重复 → `DUPLICATE_EXTENSION`）；
    - 每完成一条合法握手消息，发出（`hash` 为该条握手消息 `msg_len` 字节消息体的 64-bit FNV-1a，非 Hello 消息 `exts` 为 `0`）：
      `{"conn":C,"type":"handshake","msg_type":T,"bytes":L,"exts":E,"hash":"16hex"}`

### 3. 单连接错误隔离与 EOF 处理

- 当连接 `C` 触发任一协议错误时，立即输出 `{"conn":C,"type":"error","code":"<CODE>"}` 并将该连接置为已终止（忽略该连接后续所有外层帧，不影响其他连接）；
- 当存活连接 `C` 收到 `flags & 0x01`（EOF）时：若尚有未闭合的记录头/记录体 → 输出 `error`（`TRUNCATED_RECORD`）；若尚有未闭合的握手头/握手体 → 输出 `error`（`TRUNCATED_HANDSHAKE`）；否则输出 `{"conn":C,"type":"fin"}` 并结束该连接；
- 全部输入处理完毕时：若无外层封装错误，正常返回退出码 `0`（即使部分连接内部触发隔离 `error`）。

## Benchmark

`./tlsrec bench` 生成并解析 32 MiB（有效 TLS 记录层总字节 `>= 33,554,432`）多连接交错混合流，输出 JSON 含 `ok`、`bytes`、`events`、`seconds`、`mib_per_sec`。目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
