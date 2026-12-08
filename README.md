# netpcap (`PCX3`)

多链路层紧凑抓包容器解析器与分片重组校验工具（C11）。

## 命令入口

```bash
make all
make test
make asan
./netpcap decode <file.pcx>
./netpcap bench
```

## 格式规范（全部小端序）

### 1. 文件头（32 字节）

| 偏移 | 类型 | 字段 | 约束与错误码 |
|---|---|---|---|
| 0 | `char[4]` | `magic` | `"PCX3"`（否则 `BAD_MAGIC`） |
| 4 | `uint16` | `version` | `3`（否则 `BAD_VERSION`） |
| 6 | `uint16` | `flags` | bit0=允许压缩块，其余位必须为 0（否则 `BAD_FLAGS`） |
| 8 | `uint32` | `snaplen` | `[64, 65535]`（否则 `BAD_HEADER`） |
| 12 | `uint32` | `block_count` | `[1, 4096]`（否则 `BAD_HEADER`） |
| 16 | `uint32` | `max_reasm_flows` | `[1, 1024]`（否则 `BAD_HEADER`） |
| 20 | `uint64` | `reserved` | 必须为 `0`（否则 `BAD_HEADER`） |
| 28 | `uint32` | `hdr_crc32` | 前 28 字节标准 IEEE CRC32（否则 `BAD_CRC`） |

文件不足 32 字节返回 `TRUNCATED`；读完 `block_count` 块后若仍有剩余字节返回 `TRAILING_DATA`。

### 2. 数据块（连续 `block_count` 块）

块头 24 字节：
- `magic[4] = "PKBK"`（否则 `BAD_BLOCK_MAGIC`）
- `uint16 codec`：`0`=原始字节，`1`=LZ77 位流；当文件头 `flags & 1 == 0` 时禁止 `codec == 1`（否则 `BAD_CODEC`）
- `uint16 reserved`：必须为 `0`（否则 `BAD_BLOCK_HEADER`）
- `uint32 comp_len`：`[1, 1048576]`；`codec == 0` 时必须等于 `uncomp_len`（否则 `BAD_LENGTH`）
- `uint32 uncomp_len`：`[1, 1048576]`；若 `uncomp_len > comp_len * 32` 返回 `BOMB_LIMIT`
- `uint32 pkt_count`：`[1, 4096]`（否则 `BAD_BLOCK_HEADER`）
- `uint32 payload_crc32`：解压后 `uncomp_len` 字节的 IEEE CRC32（否则 `BAD_CRC`）

**LZ77 格式（`codec == 1`）**：循环读 1 字节控制掩码 `ctrl`（从 bit0 到 bit7 逐位消费，满 `uncomp_len` 立即停读）；bit 为 `0` 拷贝 1 字节字面量；bit 为 `1` 读小端 `uint16 token`，`dist = (token >> 4) + 1`（`1..4096`），`len = (token & 0xF) + 3`（`3..18`）。若 `dist > out_pos`、`out_pos + len > uncomp_len`、输入耗尽前未达 `uncomp_len` 或达 `uncomp_len` 后尚有未消费输入字节，返回 `BAD_LZ`（流提前截断返回 `TRUNCATED` 或 `BAD_LZ`）。

### 3. 块内帧记录（连续 `pkt_count` 条，须恰好消费至 `uncomp_len` 否则 `TRAILING_RECORD`）

帧头 24 字节：
- `uint64 ts_ns`：跨整份文件单调非递减，且 `<= 4102444800000000000`（否则 `BAD_TIMESTAMP`）
- `uint16 link_type`：仅允许 `1`（Ethernet）、`101`（RawIP）、`113`（LinuxSLL）（否则 `BAD_LINKTYPE`）
- `uint16 pkt_flags`：bit0=`is_frag`，bit1=`more_frags`，bit2=`vlan_tag`，bit3..15 必须为 0（否则 `BAD_PKT_FLAGS`）；`more_frags == 1 && is_frag == 0` 报 `BAD_FRAG`；`vlan_tag == 1 && link_type != 1` 报 `BAD_PKT_FLAGS`
- `uint32 orig_len`：`cap_len <= orig_len <= 1048576`（否则 `BAD_LENGTH`）
- `uint32 cap_len`：`1 <= cap_len <= snaplen` 且不越出块尾（否则 `BAD_LENGTH` 或 `TRUNCATED`）
- `uint32 flow_id`：非分片时必须为 `0`（否则 `BAD_FRAG`）；分片时必须非 `0`（否则 `BAD_FRAG`）

紧随其后为 `cap_len` 字节帧载荷：
- **VLAN 校验（`vlan_tag == 1`）**：载荷至少 4 字节，前 2 字节大端 TPID 为 `0x8100` 或 `0x88A8`，后 2 字节低 12 位 VLAN ID 须满足 `1 <= vid <= 4094`（否则 `BAD_VLAN`）；
- **非分片包（`is_frag == 0`）**：直接计入 `packets += 1`、`total_bytes += cap_len`，并按完整包更新 64-bit FNV-1a `digest`；
- **分片包（`is_frag == 1`）**：载荷至少 9 字节，前 8 字节为小端 `uint32 frag_off` 与 `uint32 frag_flags_reserved`（必须为 0），余下 `plen = cap_len - 8` 字节为分片数据：
  - `frag_off` 必须 8 字节对齐，`frag_off + plen <= 65536`；若 `more_frags == 1` 则 `plen` 须 `> 0` 且 8 字节对齐（否则 `BAD_FRAG`）；
  - 按 `flow_id` 追踪重组流（活跃未完成流数超 `max_reasm_flows` 返回 `FLOW_LIMIT`）；
  - 同一流任意两片区间不得重叠，不得出现两个 `more_frags == 0` 终片，任意分片结尾不得超出已宣告的终片总长（否则 `BAD_FRAG`）；
  - 当该流从 `0` 至终片总长所有字节无空洞拼齐时立即释放流槽、`reassembled += 1`、`packets += 1`、`total_bytes += total_len`，并用拼齐后的完整字节流更新 `digest`；
  - 所有块读完后若仍有未完成的残留流，返回 `INCOMPLETE_FRAG`。

### 4. 输出格式与性能目标

- 成功退出码 `0`：`{"ok":true,"blocks":B,"packets":P,"reassembled":R,"total_bytes":T,"digest":"<16hex>"}`
- 畸形退出码 `1`：`{"ok":false,"error":"<CODE>"}`
- `./netpcap bench`：处理 `>= 32 MiB` 有效抓包载荷，解码吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`。
