# binmod (`BMD2` 多节可重定位二进制镜像容器)

纯 C11 多节可重定位镜像容器 `BMD2` 校验与流式检查工具（零第三方依赖）。

## 构建与命令
- `make`：构建 `./binmod`
- `make test`：运行基础单元测试
- `make asan`：构建 `./binmod_asan` 并运行 ASan/UBSan 诊断测试
- `make bench`：构建真实的 32 MiB 压缩多节镜像并执行流式检查基准（输出吞吐与峰值 RSS）
- `python3 -B tests/test_malformed.py`：76 项畸形/合法用例，同时在发布版与 ASan/UBSan 构建上验证错误码与零诊断（需设置 `TEST_TMP` 为可写临时目录）
- `./binmod inspect <in.bmd>`：成功退出 0 并输出 JSON `{"ok":true,"sections":S,"symbols":Y,"relocs":R,"total_uncomp":U,"digest":"<16hex>"}`；失败退出 1 并输出 `{"ok":false,"error":"<CODE>"}`。

## 实现要点（流式、有界、零整文件驻留）
- 镜像从不整体载入内存：文件头与节头表（至多 1024×40 B）驻留，节数据经 64 KiB I/O 缓冲分块读取；压缩节通过固定 64 KiB 环形输出窗口解码，回溯拷贝（含重叠）无需保留完整展开节。工作内存与镜像规模无关，峰值 RSS 约 2 MiB。
- 所有多字节整数经字节序小端助手读取，输入缓冲区无对齐要求；偏移加法使用 64 位运算并显式溢出/回绕检查。
- 压缩节两遍处理：第一遍流式校验压缩字节 CRC32，第二遍有界解码并直接喂入摘要，确保 `BAD_CRC` 与 `BAD_COMPRESS`/`TRUNCATED` 判定互不掩盖。
- 摘要严格按 节名 → 符号名 → RELA 原始字节 → PROGBITS/NOTE 展开字节 的顺序做 64 位 FNV-1a；同一展开内容的压缩与未压缩镜像摘要一致。


## 二进制布局与严格校验规范（全部小端序）
1. **文件头（40 字节）**：`[magic:8B="BMD2\x7f\x01\r\n"][version:u16=1][hdr_flags:u16=0][sec_count:u32][shstr_idx:u32][reserved:u32=0][sh_off:u64][entry_sec:u32][entry_off:u32]`
   - 魔数错报 `BAD_MAGIC`，文件不足 40 字节报 `TRUNCATED`，`version!=1`/`hdr_flags!=0`/`reserved!=0`/`sec_count==0`/`shstr_idx>=sec_count`/`entry_sec>=sec_count` 报 `BAD_HEADER`，`sec_count > 1024` 报 `BOMB_LIMIT`；
   - 节头表位于 `[sh_off, sh_off + sec_count * 40 + 4)`，末 4 字节为表体 IEEE CRC32（越界报 `BAD_OFFSET`，CRC 错报 `BAD_CRC`）。
2. **节头描述符（每条 40 字节）**：`[name_off:u32][type:u32][flags:u32][link_sec:u32][file_off:u64][file_size:u32][uncomp_size:u32][align:u32][crc32:u32]`
   - `type`：`1=PROGBITS, 2=STRTAB, 3=SYMTAB, 4=RELA, 5=NOTE`（其余报 `BAD_SECTION`）；
   - `flags`：位掩码 `0x01=COMPRESSED`, `0x02=EXEC`, `0x04=WRITE`（未知位报 `BAD_SECTION`）；严格执行 **W^X**：同时置 `EXEC` 和 `WRITE` 报 `BAD_WX`；仅 `PROGBITS` 与 `NOTE` 允许置 `COMPRESSED`；未压缩时须 `file_size == uncomp_size`（违者 `BAD_SECTION`）；
   - `align` 须为 2 的幂且在 `1..4096`，且 `file_off % align == 0`（违者 `BAD_ALIGN`）；
   - 单节 `uncomp_size <= 16 MiB` 且全部节之和 `<= 64 MiB`（超限 `BOMB_LIMIT`）；
   - 所有节数据区间与节头表区间均须位于 `[40, file_size]` 且两两互不重叠（违者 `BAD_OFFSET`）；每节数据 CRC32 须匹配（违者 `BAD_CRC`）；
   - 入口节 `entry_sec` 须为带 `EXEC` 标志的 `PROGBITS` 且 `entry_off < uncomp_size`（违者 `BAD_ENTRY`）。
3. **字符串表 `STRTAB`、符号表 `SYMTAB` 与重定位表 `RELA`**：
   - `shstr_idx` 须指向 `STRTAB`；每个 `STRTAB` 长度 `>= 2` 且首尾字节必须均为 `0x00`；所有引用的字符串偏移须非 0 且指向非空可见 ASCII (`0x21..0x7E`) 以 `0x00` 结尾的串（违者 `BAD_STRTAB`）；
   - `SYMTAB` 长度须为 16 字节倍数、`link_sec` 须指向 `STRTAB`，每条 `[name_off:u32][sec_idx:u32][val_off:u32][size:u32]` 须引用合法名称、指向 `PROGBITS` 节且 `val_off + size <= uncomp_size`（违者 `BAD_SYMTAB`）；
   - `RELA` 长度须为 16 字节倍数、`link_sec` 须指向 `SYMTAB`，每条 `[target_sec:u32][offset:u32][sym_idx:u32][rtype:u32]` 中 `rtype` 仅允 `1`(4B) 或 `2`(8B)、`sym_idx < nsym`、`target_sec` 须为 `PROGBITS` 且 `offset + width <= uncomp_size`（违者 `BAD_RELOC`）。
4. **节级压缩格式（`SFLAG_COMPRESSED`）**：同控制字 LZ（`0x00..0x7F` 后接 `ctrl+1` 字面量；`0x80..0xFF` 为长度 `(ctrl&0x7F)+3` + `u16_le dist` 回溯拷贝，支持重叠），严禁 `dist==0`/`dist>dp`/`dp+len>uncomp_size`/多余尾字节（`BAD_COMPRESS`）或截断（`TRUNCATED`）。
5. **摘要 `digest`**：64 位 FNV-1a 按序更新全部节名 -> 全部符号名 -> 全部 `RELA` 节字节 -> 全部 `PROGBITS`/`NOTE` 展开字节。
6. **错误码集合**：`BAD_MAGIC`, `TRUNCATED`, `BAD_HEADER`, `BOMB_LIMIT`, `BAD_OFFSET`, `BAD_CRC`, `BAD_SECTION`, `BAD_WX`, `BAD_ALIGN`, `BAD_ENTRY`, `BAD_STRTAB`, `BAD_SYMTAB`, `BAD_RELOC`, `BAD_COMPRESS`。

## 指标要求
- 60+ 项畸形二进制镜像全部按规范优雅拒绝且 ASan/UBSan 零崩溃零报错；
- 32 MiB 基准吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`。
