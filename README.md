# elffuzz — 零依赖 ELF64 双端序无节表动态取证、重定位仿真与安全加固审计引擎

## 概览

`elffuzz` 是纯 Python 3 零外部依赖的 ELF64 二进制静态取证引擎，直接从原始字节流完成双端序（小端 / 大端）ELF64 校验、无节表剥离场景下基于 `PT_LOAD` + `PT_DYNAMIC` + `DT_HASH`/`DT_GNU_HASH` 的动态符号与依赖库还原、安全加固属性审计（`PIE`、`NX`、`RELRO`、`RWX`、`Build-ID`）、虚拟地址重定位仿真以及加密 `FORENSIC` 隐藏载荷定位解密。

## 运行与测试

```bash
python3 -m elffuzz inspect <binary.elf>
python3 -m elffuzz bench
python3 -m unittest discover -s tests
```

## ELF64 解析与校验规范

### 1. 文件头与程序头严格校验
- 必须以 64 字节 ELF64 头部开始：
  - `e_ident[0:4] == b"\x7fELF"`；
  - `e_ident[4] == 2`（`ELFCLASS64`）；
  - `e_ident[5] in (1, 2)`（`1` 为小端 `lsb`，`2` 为大端 `msb`）；
  - `e_ident[6] == 1`（`EV_CURRENT`）；
  - `e_type in (2, 3)`（`ET_EXEC = 2` 或 `ET_DYN = 3`）；
  - `e_phoff >= 64`、`e_phentsize == 56`、`e_phnum >= 1`，且 `e_phoff + e_phnum * 56 <= file_size`；
  - 节表允许剥离（`e_shoff == 0 and e_shnum == 0` 合法）；若 `e_shoff != 0` 或 `e_shnum != 0`，须满足 `e_shentsize == 64` 且 `e_shoff + e_shnum * 64 <= file_size`。
- 逐条校验 `Program Header`（56 字节 `Elf64_Phdr`）：
  - `p_offset + p_filesz <= file_size`；
  - 对于 `PT_LOAD (1)`：`p_filesz <= p_memsz`；若 `p_align > 1`，则 `p_align` 必须为 2 的幂且 `(p_vaddr - p_offset) % p_align == 0`。
- 虚拟地址到文件偏移映射 `vaddr_to_offset(vaddr, size)`：
  - 查找覆盖区间 `[vaddr, vaddr + size)` 的 `PT_LOAD` 段（满足 `p_vaddr <= vaddr` 且 `vaddr + size <= p_vaddr + p_filesz`），返回 `p_offset + (vaddr - p_vaddr)`；若无法映射返回无效并判 `INVALID`。

### 2. 无节表动态段（`PT_DYNAMIC`）与符号表还原
- 定位 `PT_DYNAMIC (2)` 段并按 16 字节 `(d_tag, d_val)` 对读取至 `DT_NULL (0)`（段内未遇 `DT_NULL` 或超界判 `INVALID`）。
- 解析以下关键标签：
  - `DT_NEEDED (1)`：字符串表偏移，提取全部共享库依赖名并按出现顺序输出 `needed`；
  - `DT_STRTAB (5)`、`DT_STRSZ (10)`：通过 `vaddr_to_offset` 定位动态字符串表；
  - `DT_SYMTAB (6)`、`DT_SYMENT (11)`（若存在须等于 `24`）：通过 `vaddr_to_offset` 定位动态符号表；
  - 动态符号总数 `dynsym_count` 推断（绝不依赖节表）：
    - 若存在 `DT_HASH (4)`：读取前两个 uint32 `(nbucket, nchain)`，符号总数为 `nchain`；
    - 否则若存在 `DT_GNU_HASH (0x6ffffef5)`：读取 `(nbuckets, symoffset, bloom_size, bloom_shift)`（4 个 uint32），跳过 `bloom_size` 个 uint64 滤镜后读 `nbuckets` 个 uint32 桶；若最大非零桶值为 `0` 则符号数为 `symoffset`，否则从最大桶索引 `idx` 起顺序遍历 `chains[idx - symoffset]` 直至遇最低位 `val & 1 == 1`，符号总数为 `idx + 1`；
    - 若 `DT_SYMTAB` 存在但既无 `DT_HASH` 也无 `DT_GNU_HASH` 判 `INVALID`；
  - 逐条解析 24 字节 `Elf64_Sym`（`st_name`, `st_info`, `st_other`, `st_shndx`, `st_value`, `st_size`），校验 `st_name < DT_STRSZ` 且以 `\0` 结尾，提取全部非空符号名按字典序去重输出 `symbols`（同时统计 `dynsym_count`、`defined_symbols`、`imported_symbols`）。

### 3. 安全加固审计与 `PT_NOTE` 解析
- `pie`：`e_type == 3`（`ET_DYN`）为 `true`，否则 `false`；
- `nx`：存在 `PT_GNU_STACK (0x6474e551)` 且 `(p_flags & 1) == 0` 为 `true`，否则 `false`；
- `rwx_segments`：所有 `PT_LOAD` 段中满足 `(p_flags & 7) == 7` 的段数量；
- `relro`：
  - 若不存在 `PT_GNU_RELRO (0x6474e552)`：`"none"`；
  - 若存在 `PT_GNU_RELRO` 且存在 `DT_BIND_NOW (24)`、或 `DT_FLAGS (30) & 0x8`、或 `DT_FLAGS_1 (0x6ffffffb) & 0x1`：`"full"`；
  - 否则：`"partial"`；
- 解析所有 `PT_NOTE (4)` 段内的连续 Note 条目（头为 3 个 uint32：`namesz, descsz, ntype`，`name` 与 `desc` 分别按 4 字节向上对齐；任意长度越出段边界判 `INVALID`）：
  - `name == b"GNU\x00"` 且 `ntype == 3`：`build_id` 为 `desc.hex()`；
  - `name == b"FORENSIC\x00"` 且 `ntype == 0x5151`：`desc` 须恰好为 24 字节（3 个 uint64：`(payload_vaddr, payload_len, seed_key)`，随文件端序解码），要求 `1 <= payload_len <= 65536` 且 `[payload_vaddr, payload_vaddr + payload_len)` 完整落入某 `PT_LOAD` 文件映射内；解密规则为逐字节 `plain[i] = cipher[i] ^ (((seed_key + i * 0x9E3779B97F4A7C15) >> ((i & 7) * 8)) & 0xFF)`（64 位无符号截断），计算 `recovered_payload_sha = sha256(plain).hexdigest()[:16]`。若无 `FORENSIC` Note，则 `recovered_payload_sha` 为 `""`。

### 4. 重定位仿真计算
- 解析 `DT_RELA (7)` / `DT_RELASZ (8)` / `DT_RELAENT (9)` 与 `DT_JMPREL (23)` / `DT_PLTRELSZ (2)`（条目大小均须为 `24`，长度须为 24 的倍数）中的全部 `Elf64_Rela`（`r_offset`, `r_info`, `r_addend`）：
  - `r_sym = r_info >> 32`，`r_type = r_info & 0xffffffff`；若 `r_sym >= dynsym_count` 判 `INVALID`；
  - 基址 `base = 0x400000`（当 `e_type == 3`）或 `0`（当 `e_type == 2`）；
  - 逐条仿真目标值（64 位无符号掩码 `0xffffffffffffffff`）：
    - `R_X86_64_RELATIVE (8)`：`target = (base + r_addend) & MASK64`；
    - `R_X86_64_64 (1)`：`target = (base + sym.st_value + r_addend) & MASK64`；
    - `R_X86_64_GLOB_DAT (6)` / `R_X86_64_JUMP_SLOT (7)`：`target = (base + sym.st_value) & MASK64`；
  - 计算 `reloc_count`（总重定位条目数）与 `reloc_hash`（对每条按出现顺序拼 `f"{(base + r_offset) & MASK64:016x}:{r_type}:{sym_name}:{target:016x}\n"` 后的 64 位 FNV-1a 十六进制摘要）。

## 命令行输出与错误处理

1. `python3 -m elffuzz inspect <binary.elf>` 成功退出码 `0`，输出单行 JSON：
   `{"op":"inspect","ok":true,"endian":"lsb|msb","pie":B,"nx":B,"rwx_segments":R,"relro":"none|partial|full","stripped":S,"build_id":"...","needed":[...],"dynsym_count":D,"defined_symbols":DS,"imported_symbols":IS,"symbols":[...],"reloc_count":RC,"reloc_hash":"<16hex>","recovered_payload_sha":"...","checksum":"<16hex>"}`
2. `python3 -m elffuzz bench` 成功退出码 `0`，输出单行 JSON：
   `{"ok":true,"samples":800,"rejected_malformed":12,"checksum":"<16hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`samples == 800`、`rejected_malformed == 12`、连续执行 `checksum` 一致、`seconds <= 0.45`、峰值 RSS `<= 96 MiB`。
3. 任何非法参数、缺失文件或畸形 ELF64 输入：退出码 `1`，向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。
