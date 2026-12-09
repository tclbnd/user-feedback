# dnswire

多报文 DNS (RFC 1035 / RFC 6891 / RFC 2782) 抓包流容器对抗解码与规范校验工具。

## 命令入口

```bash
make all
./dnswire decode <file>
./dnswire bench
make test
make asan
```

## 格式与校验规范

### 1. 外层抓包归档格式（小端序）

- **16 字节文件头**：`magic = "DNSW01\0\0"`（8 字节）、`packet_count`（`uint32`）、`flags`（`uint32`，须为 `0`）。
  - 文件不足 16 字节 → `TRUNCATED`；魔数不符 → `BAD_MAGIC`；`packet_count == 0` 或 `flags != 0` → `BAD_HEADER`。
- **随后紧跟 `packet_count` 条连续报文记录**，每条 12 字节帧头 + `msg_len` 字节 DNS 报文：
  - `reserved`（`uint16`，须为 `0`，否则 → `BAD_HEADER`）
  - `msg_len`（`uint16`，须 `>= 12`，否则 → `BAD_DNS_HEADER`；全文件累计 `msg_len` 上限 `67,108,864` 字节（64 MiB），超出 → `BOMB_LIMIT`）
  - `ts_ms`（`uint32`，抓包时间戳）
  - `crc32`（`uint32`，标准 IEEE CRC32，校验紧随的 `msg_len` 字节原始 DNS 报文；不符 → `BAD_CRC`）
- 读完所有报文后若文件有剩余字节 → `TRAILING_DATA`；中途文件不足 → `TRUNCATED`。

### 2. 内层 DNS 报文规范（大端序）

- **12 字节 DNS 头部**：`id`, `flags`, `qdcount`, `ancount`, `nscount`, `arcount`（各 `uint16`）：
  - 保留 `Z` 位（`flags & 0x0040`）必须为 `0`，且 `opcode = (flags >> 11) & 0x0F` 仅允许 `0, 1, 2, 4, 5`；违反 → `BAD_DNS_HEADER`；
  - 解析完全部 4 个段后必须恰好消费至 `msg_len` 末尾（多出未消费字节 → `TRAILING_DATA`；段内数据不足 → `TRUNCATED`）。
- **域名解码与压缩指针校验**：
  - 长度字节 `b == 0` 结束域名（含根域 `.`，线长度计 `1`）；
  - `(b & 0xC0) == 0xC0`（压缩指针）：须可读后续 1 字节，14 位目标偏移 `ptr = ((b & 0x3F) << 8) | next`：
    - `ptr < 12`（指入头部）、`ptr >= cur_offset`（前向指针或自指）、`ptr >= msg_len`、累计指针跳转超过 `32` 次或命中已访问偏移 → `BAD_POINTER`；
    - 首次跳转后，消费位置定格在该 2 字节指针之后，解码继续跟踪指针直至遇到 `0x00`；
  - `(b & 0xC0) == 0x40` 或 `0x80`（保留标签位）→ `BAD_NAME`；
  - `1 <= b <= 63`：普通标签，须有 `b` 字节可读；完整解出后的线格式总长度（所有 `1 + label_len` 加上结尾根字节 `1`）上限为 `255` 字节，超限 → `NAME_TOO_LONG`。
- **资源记录（RR）与 RDATA 校验**：
  - Question 段每条为 `QNAME + QTYPE(2) + QCLASS(2)`；
  - Answer / Authority / Additional 段每条为 `NAME + TYPE(2) + CLASS(2) + TTL(4) + RDLENGTH(2) + RDATA(RDLENGTH)`（`RDATA` 超报文边界 → `TRUNCATED`）；
  - 特定 `TYPE` 专属 RDATA 规则（违反 → `BAD_RDATA`，但内嵌域名触发的指针/标签/超长仍分别报 `BAD_POINTER`/`BAD_NAME`/`NAME_TOO_LONG`）：
    - `A (1)`：`RDLENGTH == 4`；
    - `AAAA (28)`：`RDLENGTH == 16`；
    - `NS (2)` / `CNAME (5)` / `PTR (12)`：恰好为 1 个完整域名并耗尽 `RDLENGTH`；
    - `MX (15)`：2 字节 `preference` + 恰好 1 个完整域名并耗尽 `RDLENGTH`；
    - `SOA (6)`：恰好 2 个完整域名（`MNAME`、`RNAME`）+ 20 字节固定字段并耗尽 `RDLENGTH`；
    - `TXT (16)`：`RDLENGTH >= 1`，由若干 `<slen:u8><bytes>` 串联并恰好耗尽 `RDLENGTH`；
    - `SRV (33)`：6 字节固定字段 + 恰好 1 个**禁止包含压缩指针**的完整域名并耗尽 `RDLENGTH`（若 SRV target 使用压缩指针或长度不符 → `BAD_RDATA`）；
  - **EDNS0 `OPT (41)` 伪记录校验（违规 → `BAD_EDNS`）**：
    - 仅允许出现在 **Additional 段**（若出现在 Answer 或 Authority 段 → `BAD_EDNS`）；
    - 每条 DNS 报文至多包含 **1 条 `OPT` 记录**（重复出现 → `BAD_EDNS`）；
    - `NAME` 必须为单字节根域 `0x00`（不得为非根名或指针）；
    - `CLASS`（UDP 负载大小）须 `>= 512`；
    - `RDATA` 由若干 `<opt_code:u16><opt_len:u16><opt_data>` 组成，必须恰好耗尽 `RDLENGTH`。

## 输出格式

- 成功（退出码 `0`）：`{"ok":true,"packets":P,"questions":Q,"records":R,"names":N,"digest":"16hex"}`（`records` 为 Answer+Authority+Additional 总记录数，`names` 为全文件解码的合法域名总数，含 QNAME、RR NAME 及 NS/CNAME/PTR/MX/SOA/SRV 内嵌域名；`digest` 为所有合法报文的原始字节依次送入 64 位 FNV-1a 的 16 位小写十六进制摘要）。
- 失败（退出码 `1`）：`{"ok":false,"error":"<CODE>"}`。

## Benchmark

`./dnswire bench` 生成并流式校验 32 MiB（累计 `msg_len >= 33,554,432`）固定种子含压缩指针与 EDNS0 的 DNS 报文流，输出 JSON 含 `ok`、`packets`、`questions`、`records`、`names`、`raw_bytes`、`digest`、`seconds`、`mib_per_sec`。标准目标：`mib_per_sec >= 150.0`、峰值驻留内存 `<= 16 MiB`、`make asan` 零报错。
