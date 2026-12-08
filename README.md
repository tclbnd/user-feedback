# imgchunk (`PNX2` 容器)

纯 C11 分块位流压缩图像容器 `PNX2` 编解码与校验工具（零第三方依赖）。

## 构建与命令
- `make`：构建 `./imgchunk`
- `make test`：运行基础单元测试
- `make asan`：构建 `./imgchunk_asan` 并运行 ASan/UBSan 诊断测试
- `make bench`：运行 32 MiB 解码基准
- `./imgchunk encode <w> <h> <color_type> <pixels.raw> <out.pnx> [--plte <plte.bin>]`
- `./imgchunk decode <in.pnx> [--dump <pixels.raw>]`：成功退出 0 并输出 JSON `{"ok":true,"width":W,"height":H,"color_type":C,"raw_bytes":R,"chunks":N,"idat_chunks":D,"meta_count":M,"pixel_digest":"<16hex>"}`；失败退出 1 并输出 `{"ok":false,"error":"<CODE>"}`。

## 容器与块规范
1. **魔数**：文件首 8 字节固定为 `PNX2\r\n\x1a\n`。
2. **分块结构**：连续 `[len:u32_be][type:4B ASCII字母][data:len][crc32:u32_be]`，CRC32 对 `type || data` 采用 IEEE 802.3 多项式计算。
3. **关键块与顺序约束**：
   - `IHDR`：必为第 1 块、仅出现 1 次、长度 17 字节：`[w:u32_be][h:u32_be][bit_depth=8][color_type][comp=0][filter=0][interlace=0][reserved=0]`；`w,h >= 1`，`color_type` 仅允许 `0`(灰 1B)、`2`(RGB 3B)、`3`(索引 1B)、`6`(RGBA 4B)；展开扫描线总字节 `h * (1 + w * bpp)` 不得超过 `64 MiB`（超限报 `BOMB_LIMIT`）。
   - `PLTE`：仅出现 0 或 1 次，须在所有 `IDAT` 之前，禁止用于 `color_type==0`，`color_type==3` 时必选；长度须为 3 的倍数且在 `3..768` 之间（违规报 `BAD_PLTE`）。
   - `tRNS`：仅出现 0 或 1 次，须在所有 `IDAT` 之前，禁止用于 `color_type==6`；`color_type==3` 时须位于 `PLTE` 之后且 `1 <= len <= plte_entries`；`color_type==0` 须 `len==2`，`color_type==2` 须 `len==6`（违规报 `BAD_TRNS`）。
   - `IDAT`：至少 1 块，多块 `IDAT` 必须严格连续（中间不得插入其他块），拼接后构成完整内层位流载荷。
   - `IEND`：必为末块、长度 0，其后不得有任何尾随字节（尾随报 `TRAILING_BYTES`）。
   - 其他块：首字节为大写字母的未知关键块一律拒收（`BAD_CHUNK`）；首字节为小写字母的辅助块在校验 CRC 通过后安全跳过。其中 `meta` 辅助块格式为 `key\0value`（键值均非空、合法 UTF-8、不含 `<0x20` 或 `0x7F` 控制字符，全部 `meta` 总长度不超过 64 KiB，违者报 `BAD_CHUNK`）。
4. **内层位流与行滤波**：
   - 拼接后的 `IDAT` 以 8 字节头起始：`[raw_len:u32_be][flags=0][pad:3B=0]`，`raw_len` 须精确等于 `h * (1 + w * bpp)`；
   - 紧接 LSB-first 比特流：控制位 `0` 后接 8-bit 字面量；控制位 `1` 后接 15-bit `dist-1`（距离 `1..32768`）与 8-bit `len-3`（长度 `3..258`），支持 `dist < len` 重叠拷贝。严格禁止 `dist > out_pos`、`out_pos + len > raw_len`、未清零尾填充比特、或尾部多余未消费字节（均报 `BAD_BITSTREAM`，截断报 `TRUNCATED`）。
   - 每行以 1 字节滤波器标签（`0=None, 1=Sub, 2=Up, 3=Average, 4=Paeth`，其他值报 `BAD_FILTER`）起始，后接 `w * bpp` 滤波字节；`color_type==3` 时解滤波后每像素值须小于 `plte_entries`（越界报 `BAD_INDEX`）。
   - `pixel_digest` 为解滤波后全部像素字节的 FNV-1a 64-bit 校验和。
5. **错误码集合**：`BAD_MAGIC`, `TRUNCATED`, `BAD_CRC`, `BAD_CHUNK`, `BAD_HEADER`, `BAD_PLTE`, `BAD_TRNS`, `BAD_BITSTREAM`, `BAD_FILTER`, `BAD_INDEX`, `BOMB_LIMIT`, `TRAILING_BYTES`。

## 指标要求
- 全部合法多块/多滤波/索引图无损一致，60+ 类畸形字节流全部优雅报错且发布版与 ASan/UBSan 零崩溃零报错；
- 32 MiB 基准解码吞吐 `>= 85 MiB/s`，峰值驻留内存 `<= 14 MiB`。
