# msgpackx (`MPX2` 嵌套二进制结构流容器)

纯 C11 紧凑嵌套二进制 RPC 结构流容器 `MPX2` 流式解码与校验工具（零第三方依赖）。

## 构建与命令
- `make`：构建 `./msgpackx`
- `make test`：运行基础单元测试
- `make asan`：构建 `./msgpackx_asan` 并运行 ASan/UBSan 诊断测试
- `make bench`：运行 32 MiB 多帧流式解码基准
- `./msgpackx decode <in.mpx>`：成功退出 0 并输出 JSON `{"ok":true,"frames":F,"nodes":N,"total_bytes":B,"digest":"<16hex>"}`；失败退出 1 并输出 `{"ok":false,"error":"<CODE>"}`。

## 帧与类型规范（全部大端序）
1. **文件由 1 帧或多帧首尾相连组成（空文件报 `BAD_MAGIC`，首帧后出现非 `MPX2` 尾随字节报 `TRAILING_BYTES`）**：
   - 帧头 16 字节：`[magic:4B="MPX2"][version:u8=1][flags:u8][dict_count:u16][body_len:u32][crc32:u32]`；
   - `flags` 仅允 `0x00` 或 `0x01`(含字典)，`version!=1`、非法 flags、`flags==0 && dict_count!=0` 或 `body_len==0` 报 `BAD_HEADER`；`body_len > 8 MiB` 报 `BOMB_LIMIT`；
   - 含字典时 `1 <= dict_count <= 4096`，每条 `[len:u16][utf8:len]`（`1..512` 字节，合法 UTF-8、禁止 NUL、同帧字典项不得重复，违者 `BAD_DICT`）；
   - IEEE CRC32 覆盖 `hdr[4..11]` + 完整字典区 + `body`（不符报 `BAD_CRC`）。
2. **内层值标签（支持多条顶层值顺序衔接）**：
   - `0x00` null、`0x01` false、`0x02` true；
   - `0x10` i64 (8B)、`0x11` u64 (8B)、`0x12` f64 (8B IEEE754，禁止 NaN/Inf 否则报 `BAD_FLOAT`)；
   - `0x20` str (`u32 len` + 严格 UTF-8，`len <= 1 MiB`，超限 `BOMB_LIMIT`，坏 UTF-8 报 `BAD_UTF8`)；
   - `0x21` dict_str (`u16 idx`，须 `< dict_count` 否则报 `BAD_DICT`)；
   - `0x22` bin (`u32 len` + bytes，`len <= 4 MiB`，超限 `BOMB_LIMIT`)；
   - `0x23` ext_ts (12B: `i64 sec` + `u32 nsec`，须 `nsec < 1000000000` 否则报 `BAD_EXT`)；
   - `0x30` array (`u32 count` + `count` 值，`count <= 100000`)；
   - `0x31` map (`u32 count` + `count` 对 `(key, val)`，键须为 `0x20` 或 `0x21`，其他报 `BAD_KEY`；同 Map 内严禁任何重复键（含 inline `0x20` 与 `0x21` 字典键同文冲突），重复报 `DUP_KEY`)；
   - 未知标签报 `BAD_TAG`；嵌套深度超过 `64` 报 `DEPTH_LIMIT`；全流总节点数超 `2000000` 报 `BOMB_LIMIT`；任何截断报 `TRUNCATED`。
3. **摘要 `digest`**：64 位 FNV-1a 按解码顺序更新每个值标签与原始负载字节（`0x21` 与 Map 键更新解析后的 UTF-8 字符串字节，Map 键不额外混入键标签）。
4. **错误码集合**：`BAD_MAGIC`, `TRUNCATED`, `BAD_HEADER`, `BAD_CRC`, `BAD_DICT`, `BAD_TAG`, `BAD_FLOAT`, `BAD_UTF8`, `BAD_EXT`, `BAD_KEY`, `DUP_KEY`, `DEPTH_LIMIT`, `BOMB_LIMIT`, `TRAILING_BYTES`。

## 指标要求
- 60+ 类畸形结构流全部按规范优雅拒绝且 ASan/UBSan 零崩溃零报错；
- 32 MiB 多帧流式解码吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`。
