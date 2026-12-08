# cborz (`CBZ4`)

确定性规范二进制对象编码多帧容器（Deterministic CBOR 子集 + LZ77 位流）解码与对抗校验工具（C11，零外部依赖）。

## 命令入口

```bash
make all          # 发布版 cborz
make test         # test_basic.py + test_strict.py（发布版）
make asan         # ASAN/UBSAN 构建 + test_asan.py + test_strict.py（原生诊断）
make bench        # 32 MiB 多帧基准（吞吐 + 峰值驻留内存预算）
./cborz decode <file.cbz>
./cborz bench
```

`tests/test_strict.py` 收录 108 类畸形/非规范载荷与帧/头/位流用例，逐条断言规范错误码；
在发布版与原生诊断构建下均要求零崩溃、零 sanitizer 诊断。深嵌套、合法深嵌套多帧项数与
摘要、吞吐与峰值内存预算也在其中校验。

## 格式规范（容器头字段全小端序，载荷内对象编码按 RFC 8949 大端序）

### 1. 文件头（24 字节）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"CBZ4"`（否则 `BAD_MAGIC`） |
| 4 | `uint16` | `version` | `4`（否则 `BAD_VERSION`） |
| 6 | `uint16` | `flags` | bit0=允许压缩帧，其余位必须为 0（否则 `BAD_FLAGS`） |
| 8 | `uint32` | `frame_count` | `[1, 4096]`（否则 `BAD_HEADER`） |
| 12 | `uint32` | `max_items` | `[1, 65536]`（每帧允许最大对象项数，否则 `BAD_HEADER`） |
| 16 | `uint32` | `reserved` | 必须为 `0`（否则 `BAD_HEADER`） |
| 20 | `uint32` | `hdr_crc32` | 前 20 字节标准 IEEE CRC32（否则 `BAD_CRC`） |

文件不足 24 字节返回 `TRUNCATED`；读完 `frame_count` 帧后若有剩余字节返回 `TRAILING_DATA`。

### 2. 数据帧（连续 `frame_count` 帧，20 字节帧头 + `comp_len` 字节载荷）

- `magic[4] = "CFRM"`（否则 `BAD_FRAME_MAGIC`）
- `uint16 codec`：`0`=Raw，`1`=LZ77；`flags & 1 == 0` 时禁 `codec == 1`（否则 `BAD_CODEC`）
- `uint16 reserved`：必须为 `0`（否则 `BAD_FRAME_HEADER`）
- `uint32 comp_len`、`uint32 uncomp_len`：均须落在 `[1, 1048576]`；`codec == 0` 须二者相等（否则 `BAD_LENGTH`）；`uncomp_len > comp_len * 32` 返回 `BOMB_LIMIT`
- `uint32 payload_crc32`：解压后 `uncomp_len` 字节的 IEEE CRC32（否则 `BAD_CRC`）

**LZ77 位流格式（`codec == 1`）**：循环读控制掩码 `ctrl`（LSB 优先，输出满 `uncomp_len` 立即停读，且该掩码剩余未使用比特必须全为 `0`）；bit `0` 读 1 字面字节，bit `1` 读小端 `uint16 token`，`dist = token >> 4`、`len = (token & 0xF) + 3`，要求 `1 <= dist <= 2048`、`dist <= 已输出字节数`、`已输出 + len <= uncomp_len`；距离非法、回溯越界、输入截断或存在多余输入字节返回 `BAD_LZ`。

### 3. 帧载荷：确定性规范对象编码子集（恰好解析 1 个顶层对象并消费全部 `uncomp_len` 字节，多余返回 `TRAILING_ITEM`）

每个对象项以 1 字节首部开始，高 3 位为主类型 `mt`，低 5 位为附加信息 `ai`。

- **首部与整数最短编码**：`ai <= 23` 直接取值；`ai == 24/25/26/27` 分别跟随 1/2/4/8 字节大端无符号值，且取值必须分别 `>= 24`、`>= 256`、`>= 65536`、`>= 4294967296`（非最短编码返回 `NON_SHORTEST`）；`ai` 为 `28/29/30` 返回 `BAD_AI`；`ai == 31`（不定长）对主类型 `2/3/4/5` 返回 `INDEFINITE`，对主类型 `7` 返回 `BAD_BREAK`，其余返回 `BAD_AI`
- **`mt 0` 无符号整数**：取值范围即 `uint64`
- **`mt 1` 负整数**：实际值为 `-1 - n`，要求 `n <= 9223372036854775807`（否则 `INT_RANGE`）
- **`mt 2` 字节串**：长度须落在剩余载荷内（否则 `TRUNCATED`）
- **`mt 3` 文本串**：长度须落在剩余载荷内；内容必须为严格有效 UTF-8，禁过长编码、代理项 `U+D800..U+DFFF`、超过 `U+10FFFF` 的码位与截断序列（否则 `BAD_UTF8`）
- **`mt 4` 定长数组**：声明项数须 `<= max_items`（否则 `ITEM_LIMIT`）
- **`mt 5` 定长映射**：声明键值对数须 `<= max_items`；键只能是无符号整数、负整数、字节串或文本串（否则 `BAD_MAP_KEY`）；同一映射内相邻键的完整编码字节序列必须严格按无符号字节序递增，短序列为前缀时在前（乱序或重复键返回 `MAP_ORDER`）
- **`mt 6` 标签**：子集不收，返回 `TAG_FORBIDDEN`
- **`mt 7` 简单值与浮点**：仅允许 `ai == 20/21/22`（`false`/`true`/`null`）与 `ai == 25/26/27`（半精度/单精度/双精度）；`ai <= 19` 与 `ai == 24` 返回 `SIMPLE_FORBIDDEN`，`ai == 23`（`undefined`）返回 `UNDEFINED_FORBIDDEN`
  - 浮点必须用能精确表示该取值的最短形式：单精度值若可无损装入半精度、双精度值若可无损装入单精度，均返回 `BAD_FLOAT`（因此正负无穷只能用半精度编码）
  - 非数仅允许规范形式 `0xf9 0x7e 0x00`，其余任何非数编码返回 `BAD_NAN`
- **深度与项数上限**：数组与映射的嵌套深度上限为 `64`（超限返回 `DEPTH_LIMIT`，解析器须用显式栈，不得因深嵌套触发栈溢出）；单帧累计对象项数（含映射键）超过 `max_items` 返回 `ITEM_LIMIT`
- 载荷在对象中途耗尽返回 `TRUNCATED`

### 4. 输出格式与性能目标

- 成功退出码 `0`：`{"ok":true,"frames":F,"items":N,"total_bytes":T,"digest":"<16hex>"}`，`digest` 为按帧顺序对解压后载荷字节做 FNV-1a 64 位累积
- 畸形退出码 `1`：`{"ok":false,"error":"<CODE>"}`
- `./cborz bench`：处理 `>= 32 MiB` 有效载荷，解码吞吐 `>= 120 MiB/s`、峰值驻留内存 `<= 12 MiB`
