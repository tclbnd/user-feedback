# zarpack (`ZAR5`)

多类型安全归档容器（普通文件 / 目录 / 符号链接 / 硬链接 + LZ77 位流）解码与逃逸对抗校验工具（C11）。

## 命令入口

```bash
make all
make test
make asan
./zarpack decode <archive.zar>
./zarpack bench
```

## 格式规范（全部小端序）

### 1. 文件头（32 字节）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"ZAR5"`（否则 `BAD_MAGIC`） |
| 4 | `uint16` | `version` | `5`（否则 `BAD_VERSION`） |
| 6 | `uint16` | `flags` | bit0=允许 LZ77 压缩成员，其余位必须为 0（否则 `BAD_FLAGS`） |
| 8 | `uint32` | `entry_count` | `[1, 4096]`（否则 `BAD_HEADER`） |
| 12 | `uint32` | `max_total_uncomp` | `[1, 67108864]`（否则 `BAD_HEADER`） |
| 16 | `uint32` | `max_link_depth` | `[1, 16]`（否则 `BAD_HEADER`） |
| 20 | `uint64` | `reserved` | 必须为 `0`（否则 `BAD_HEADER`） |
| 28 | `uint32` | `hdr_crc32` | 前 28 字节标准 IEEE CRC32（否则 `BAD_CRC`） |

文件不足 32 字节返回 `TRUNCATED`；读完 `entry_count` 成员后若还有剩余字节返回 `TRAILING_DATA`。

### 2. 成员条目（连续 `entry_count` 条）

成员头 32 字节：
- `magic[4] = "ZENT"`（否则 `BAD_ENTRY_MAGIC`）
- `uint8 kind`：`1`=FILE、`2`=DIR、`3`=SYMLINK、`4`=HARDLINK（否则 `BAD_KIND`）
- `uint8 codec`：`0`=Raw、`1`=LZ77；仅 `kind == 1` 且文件头 `flags & 1` 允许 `1`（否则 `BAD_CODEC`）
- `uint16 mode`：仅允许常规权限位 `0..0777`（禁 setuid/setgid/sticky 与高位非零，否则 `BAD_MODE`）
- `uint16 path_len`：`[1, 256]`（否则 `BAD_PATH`）
- `uint16 target_len`：`kind==3||4` 时 `[1, 256]`，`kind==1||2` 时必须 `0`（否则 `BAD_LINK`）
- `uint32 comp_len`、`uint32 uncomp_len`：
  - `kind != 1` 时二者必须均为 `0`（否则 `BAD_LENGTH`）；
  - `kind == 1` 时均 `<= 1048576`；`codec == 0` 须 `comp_len == uncomp_len`（否则 `BAD_LENGTH`）；`codec == 1` 须 `comp_len >= 1 && uncomp_len >= 1` 且 `uncomp_len <= comp_len * 32`（超限 `BOMB_LIMIT`）；
  - 所有成员累计 `uncomp_len` 不得超过 `max_total_uncomp`（超限 `BOMB_LIMIT`）。
- `uint64 mtime_sec`：`<= 4102444800`（否则 `BAD_MTIME`）
- `uint32 payload_crc32`：`kind == 1` 为解压后载荷 IEEE CRC32；`kind != 1` 必须为 `0`（否则 `BAD_CRC`）

紧随 `path[path_len]`、`target[target_len]`（若有）与 `payload[comp_len]`（若有）：
- **路径与树安全校验**：
  - `path` 与 `target` 必须为严格有效 UTF-8 且不含 `\0`（否则 `BAD_UTF8`）；
  - `path` 禁止前导 `/`、反斜杠 `\`、空段 `//`、尾 `/`、`.` 或 `..` 段、以及形如 `C:` 的盘符前缀（否则 `PATH_TRAVERSAL`）；
  - 禁止同名重复路径；若某路径的任意祖先前缀已注册为普通文件/硬链接（非目录），或当前非目录条目作为已有条目的祖先前缀，返回 `PATH_CONFLICT`；若某路径的任意祖先前缀已注册为符号链接（或后来出现以某符号链接为前缀的子路径），返回 `SYMLINK_ESCAPE`；
- **硬链接校验（`kind == 4`）**：`target` 须通过路径校验且必须是此前已出现过的普通文件条目（`kind == 1`），不得指向目录、自身、符号链接或不存在的条目（否则 `BAD_LINK`）；
- **符号链接校验（`kind == 3`）**：`target` 禁止前导 `/`、反斜杠 `\` 及盘符前缀；从当前符号链接所在父目录按段模拟规范化（`.` 忽略、`..` 弹出一层），任何时刻弹出超出归档根返回 `SYMLINK_ESCAPE`；全部条目读完后，逐跳解析每个符号链接指向的目标是否继续命中符号链接，若形成闭环或跳数超过 `max_link_depth` 返回 `SYMLINK_LOOP`；
- **LZ77 位流格式（`codec == 1`）**：循环读控制字节 `ctrl`（LSB 优先，满 `uncomp_len` 立即停读）；bit `0` 读 1 字面字节，bit `1` 读小端 `uint16 token`，`dist = (token >> 4) + 1`、`len = (token & 0xF) + 3`；越界、截断或剩余输入字节返回 `BAD_LZ`。

### 3. 输出格式与性能目标

- 成功退出码 `0`：`{"ok":true,"entries":E,"files":F,"links":L,"total_bytes":T,"digest":"<16hex>"}`
- 畸形退出码 `1`：`{"ok":false,"error":"<CODE>"}`
- `./zarpack bench`：处理 `>= 32 MiB` 有效归档载荷，解码吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`。
