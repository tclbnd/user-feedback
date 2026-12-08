# bencodez (`BCZ2`)

规范字典序嵌套二进制编码多帧容器（Canonical Bencode + LZ77 位流）解码与对抗校验工具（C11）。

## 命令入口

```bash
make all
make test
make asan
./bencodez decode <file.bcz>
./bencodez bench
```

## 格式规范（头字段全小端序）

### 1. 文件头（24 字节）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"BCZ2"`（否则 `BAD_MAGIC`） |
| 4 | `uint16` | `version` | `2`（否则 `BAD_VERSION`） |
| 6 | `uint16` | `flags` | bit0=允许压缩帧，其余位必须为 0（否则 `BAD_FLAGS`） |
| 8 | `uint32` | `frame_count` | `[1, 4096]`（否则 `BAD_HEADER`） |
| 12 | `uint32` | `max_nodes` | `[1, 65536]`（每帧允许最大节点数，否则 `BAD_HEADER`） |
| 16 | `uint32` | `reserved` | 必须为 `0`（否则 `BAD_HEADER`） |
| 20 | `uint32` | `hdr_crc32` | 前 20 字节标准 IEEE CRC32（否则 `BAD_CRC`） |

文件不足 24 字节返回 `TRUNCATED`；读完 `frame_count` 帧后若有剩余字节返回 `TRAILING_DATA`。

### 2. 数据帧（连续 `frame_count` 帧）

帧头 20 字节：
- `magic[4] = "BFRM"`（否则 `BAD_FRAME_MAGIC`）
- `uint16 codec`：`0`=Raw，`1`=LZ77；`flags & 1 == 0` 时禁 `codec == 1`（否则 `BAD_CODEC`）
- `uint16 reserved`：必须为 `0`（否则 `BAD_FRAME_HEADER`）
- `uint32 comp_len`、`uint32 uncomp_len`：`[1, 1048576]`；`codec == 0` 须 `comp_len == uncomp_len`（否则 `BAD_LENGTH`）；`uncomp_len > comp_len * 32` 返回 `BOMB_LIMIT`
- `uint32 payload_crc32`：解压后 `uncomp_len` 字节的 IEEE CRC32（否则 `BAD_CRC`）

**LZ77 位流格式（`codec == 1`）**：循环读控制掩码 `ctrl`（LSB 优先，满 `uncomp_len` 立即停读）；bit `0` 读 1 字面字节，bit `1` 读小端 `uint16 token`，`dist = (token >> 4) + 1`、`len = (token & 0xF) + 3`；越界、截断或剩余输入字节返回 `BAD_LZ`。

### 3. 帧内规范嵌套编码值（恰好解析 1 个顶层值并消费全部 `uncomp_len` 字节，多余返回 `TRAILING_VALUE`）

- **整数 `i<decimal>e`**：
  - 禁止空值 `ie`、禁止负零 `i-0e`、禁止正号 `i+1e`、禁止前导零 `i01e`/`i-01e`、禁止非十进制字符；
  - 须严格落在有符号 64 位整数 `[-9223372036854775808, 9223372036854775807]` 范围内（否则 `BAD_INT`）；
- **字节串 `<len>:<bytes>`**：
  - `<len>` 必须为无符号十进制非负整数，禁止前导零（仅 `"0"` 允许以 `0` 开头）、禁止 `+`/`-`、后紧跟 `:` 与恰好 `<len>` 字节数据（非法语法 `BAD_STR`，剩余字节不足 `TRUNCATED`）；
- **列表 `l<items...>e`**：任意多个元素至 `e` 闭合；
- **字典 `d<key><val>...e`**：成对键值至 `e` 闭合；
  - 每个 `key` 必须为字节串（否则 `BAD_DICT_KEY`）且严格有效 UTF-8 无 NUL 字节（否则 `BAD_UTF8`）；
  - 同一字典内相邻键必须按原始无符号字节序严格升序排列（`prev < cur`，重复或逆序返回 `BAD_DICT_ORDER`）；
- **深度与节点上限**：
  - 容器（列表/字典）嵌套深度超过 `64` 返回 `DEPTH_LIMIT`；
  - 单帧累计值节点数（含整数、字节串、列表、字典、字典键）超过 `max_nodes` 返回 `NODE_LIMIT`；
  - 任何未闭合容器或非法类型前缀返回 `BAD_SYNTAX` / `TRUNCATED`。

### 4. 输出格式与性能目标

- 成功退出码 `0`：`{"ok":true,"frames":F,"nodes":N,"total_bytes":T,"digest":"<16hex>"}`
- 畸形退出码 `1`：`{"ok":false,"error":"<CODE>"}`
- `./bencodez bench`：处理 `>= 32 MiB` 有效嵌套编码载荷，解码吞吐 `>= 120 MiB/s`、峰值驻留内存 `<= 12 MiB`。
