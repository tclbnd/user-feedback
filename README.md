# hpackmux — 零依赖 HTTP/2 HPACK 状态化多帧首部编解码与畸形字节流对抗引擎

## 概览

`hpackmux` 是纯 C++17 实现的零外部依赖 HTTP/2 首部压缩引擎（严格遵循 RFC 7541），支持 61 项静态表、按字节计费淘汰的 FIFO 动态表、任意前缀长度变长整数编解码、完整 257 符号（含 EOS）RFC 7541 规范静态哈夫曼编解码、多帧流式上下文状态维护以及针对畸形哈夫曼填充/越界索引/动态表尺寸注入等协议攻击的严格防御。

## 构建与运行

```bash
make all
./hpackmux encode <in.jsonl> <out.bin> [--max-table-size N] [--huffman]
./hpackmux decode <in.bin> <out.jsonl> [--max-table-size N]
./hpackmux bench
make test
make asan
```

## 帧容器与 JSONL 协议

### 1. 多帧二进制容器格式（`<out.bin>` / `<in.bin>`）

文件由 `0` 个或多个连续帧首尾拼接而成，每帧结构为：
- `4` 字节无符号大端整数 `frame_len`（允许 `0`，表示空首部块）；
- 紧随其后的 `frame_len` 字节原始 RFC 7541 HPACK 首部块（Header Block Fragment）。

所有帧在同一编解码会话中共享同一个动态表上下文。若文件末尾残留不足 4 字节或声明长度超出文件剩余字节数，须判定为 `INVALID`。

### 2. JSONL 首部流格式（`<in.jsonl>` / `<out.jsonl>`）

每行是一个单行 JSON 对象，代表一帧（输入忽略空行）：

```json
{"resizes":[0,1024],"headers":[{"name":":method","value":"GET","mode":"indexed"},{"name":"authorization","value":"Bearer tok","mode":"never_index"}]}
```

- 输入字段：
  - `headers`（必填数组）：元素为对象 `{"name":"...","value":"...","mode":"indexed"|"no_index"|"never_index"}`；`mode` 可省略，默认为 `"indexed"`；
  - `resizes`（可选非负整数数组）：在该帧首部块最开头按顺序发出的动态表容量更新指令序列，任意元素超过 `--max-table-size` 视为非法输入；
- 解码输出 `<out.jsonl>`：每帧输出一行 JSON：
  `{"headers":[{"name":"...","value":"...","never_index":false},...]}`
  其中仅当该首部以 RFC 7541 永不索引格式（`0001xxxx`）编码时 `"never_index"` 为 `true`，其余情况为 `false`。字符串中的控制字符（`0x00..0x1f`）、引号与反斜杠均按标准 JSON 规范转义。

## 核心协议规范（RFC 7541）

1. **静态表与动态表**：
   - 索引 `1..61` 为 RFC 7541 Appendix A 全部 61 项静态表；索引 `62..61+len(dyn)` 为动态表，最新插入项始终位于索引 `62`；
   - 动态表单条记录体积精确定义为 `name.size() + value.size() + 32` 字节；
   - 默认协商上限 `--max-table-size` 为 `4096`（允许非负整数，上限 `1048576`）；
   - 插入新记录前须从最旧端循环驱逐，直至 `dyn_bytes + entry_size <= current_max_table_size`；若单条记录本身 `entry_size > current_max_table_size`（RFC 7541 §4.4），**不得报错**，须清空整个动态表并不插入该记录，同时正常输出该首部。
2. **首部块表示法与动态表尺寸更新**：
   - `1xxxxxxx`（7 位前缀）：索引首部字段，索引 `0` 或超范围非法；
   - `01xxxxxx`（6 位前缀）：增量索引字面量（索引 `0` 表示新名称，否则复用静态/动态表名称；解码时先读取再插入动态表）；
   - `0000xxxx`（4 位前缀）：不索引字面量；
   - `0001xxxx`（4 位前缀）：永不索引字面量（绝不写入动态表，输出 `never_index: true`）；
   - `001xxxxx`（5 位前缀）：动态表尺寸更新。**只允许出现在首部块开头（任何首部字段出现之后再遇此指令一律判 `INVALID`）**；更新值不得超过协商上限 `--max-table-size`；执行降容时立即按最旧优先驱逐超额条目。
3. **变长整数与规范静态哈夫曼**：
   - 按 RFC 7541 §5.1 解析 `N` 位前缀整数，超过 `uint32_t` 上限或续字节超过 7 字节、或位流提前截断均须报 `INVALID`；
   - 字符串首字节最高位 `H=1` 表示采用 RFC 7541 Appendix B 完整 257 符号（`0..255` + `EOS=256`）规范哈夫曼编码；
   - 哈夫曼解码安全红线：若解码流中出现 `EOS(256)` 编码、或末尾剩余填充位超过 `7` 比特、或末尾填充位不全为 `1`（非 EOS 前缀），一律判 `INVALID`。

## 命令行输出与错误处理

1. `./hpackmux encode <in.jsonl> <out.bin> [--max-table-size N] [--huffman]`：
   - 成功退出码 `0` 输出单行 JSON：
     `{"op":"encode","ok":true,"frames":F,"headers":H,"raw_bytes":R,"wire_bytes":W,"dyn_entries":E,"dyn_bytes":B,"checksum":"<16位小写hex>"}`
2. `./hpackmux decode <in.bin> <out.jsonl> [--max-table-size N]`：
   - 成功退出码 `0` 输出单行 JSON：
     `{"op":"decode","ok":true,"frames":F,"headers":H,"dyn_entries":E,"dyn_bytes":B,"never_indexed":NI,"checksum":"<16位小写hex>"}`
3. 任何非法参数、多余参数、缺失文件、非法 JSONL、畸形 HPACK 字节流或安全校验失败：退出码 `1`，向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`，且不得覆盖或残留半截输出文件。
4. `./hpackmux bench`：
   - 构造 `2000` 帧混合 HTTP/2 首部流（含重复会话头、动态表扩缩容、敏感 `never_index` 首部、超容量巨型首部与哈夫曼压缩），执行完整编码与解码往返并逐帧逐字段校验一致性与 `never_index` 保真，同时对 `16` 类畸形字节流逐一验证拦截，退出码 `0` 输出单行 JSON：
     `{"ok":true,"frames":2000,"headers":H,"rejected_malformed":16,"compression_ratio":R,"checksum":"<16位小写hex>","seconds":S,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`frames == 2000`、`headers >= 16000`、`rejected_malformed == 16`、`compression_ratio <= 0.55`、`seconds <= 0.40`、峰值 RSS `<= 48 MiB`。
