# cborsec — 零依赖 RFC 8949 严格确定性 CBOR 编解码与畸形流对抗引擎

## 概览

`cborsec` 是纯 C++17 实现的零外部依赖 RFC 8949（§4.2 Core Deterministic Encoding）CBOR 编解码与严格校验引擎，支持结构化 JSON 与确定性 CBOR 双向转换、最短宽度参数核验、规范字节序映射键校验、严格 UTF-8 验证、迭代式防深度爆栈与防长度声明内存炸弹拦截。

## 构建与运行

```bash
make all
./cborsec encode <in.json> <out.cbor>
./cborsec decode <in.cbor>
./cborsec bench
make test
make asan
```

## 确定性 CBOR 编码规范（RFC 8949 §4.2）

支持 CBOR 全部核心主类型：
- Major 0（无符号整数 `0 .. 2^64-1`）、Major 1（负整数 `-2^64 .. -1`，编码参数 `arg = -1 - val`）；
- Major 2（字节串）、Major 3（严格合法 UTF-8 文本串）；
- Major 4（数组）、Major 5（映射 Map）；
- Major 7 简单值：`false`（`0xf4`）、`true`（`0xf5`）、`null`（`0xf6`），以及 IEEE-754 浮点（`0xf9` half / `0xfa` float32 / `0xfb` float64）。

### 严格确定性与对抗安全红线

1. **最短参数编码（Non-canonical rejection）**：
   - `arg < 24` 必须直接内联在附加信息 `ai = arg`；
   - `24 <= arg <= 255` 必须使用 `ai = 24`（1 字节）；
   - `256 <= arg <= 65535` 必须使用 `ai = 25`（2 字节大端）；
   - `65536 <= arg <= 4294967295` 必须使用 `ai = 26`（4 字节大端）；
   - `arg >= 4294967296` 使用 `ai = 27`（8 字节大端）；
   - 禁止不定长编码（`ai = 31`）及保留附加信息（`ai = 28, 29, 30`）；
   - 浮点值须满足最短无损 IEEE-754 表示（如 `0.0`、`1.5` 须降级为 16 位 `0xf9` 编码，任意 `NaN` 须规范化为 `0xf97e00`，且不保留可无损缩窄的 64 位/32 位冗余浮点）；违反任一项判为 `NON_CANONICAL`。
2. **规范映射键序与去重（RFC 8949 §4.2.1）**：
   - 同一映射内任意相邻键的**原始规范 CBOR 编码字节序列**必须满足严格升序字典序（按无符号字节逐位比较，较短前缀排在前）；
   - 若相邻键字节序列完全相同判为 `DUPLICATE_KEY`；若顺序颠倒判为 `NON_CANONICAL`。
3. **严格 UTF-8 文本校验**：
   - Major 3 文本串必须为合法 UTF-8，拒绝过长编码（overlong，如 `C0 AF`）、UTF-16 孤立代理项（`U+D800 .. U+DFFF`）、超 `U+10FFFF` 码位以及截断/孤立续字节；违反判为 `BAD_UTF8`。
4. **嵌套深度上限与防内存炸弹**：
   - 容器（数组、映射）最大允许嵌套深度为 **`64`**（根节点深度为 `1`，第 `65` 层嵌套容器立即拒绝并返回 `DEPTH_LIMIT`）；解码必须使用显式迭代状态机，严禁对超深输入递归栈溢出；
   - 严禁在未检查剩余字节下界前按头部声明元素数直接预分配大内存（例如数十字节畸形文件声称包含 `10^9` 个元素必须在毫秒内安全拒绝且峰值内存不超过 48 MiB）。
5. **完整性校验**：
   - 空文件、任意位置截断、尾随多余字节、不支持的语义标签（Major 6）或未定义简单值，均返回退出码 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

## 命令协议

### 1. `./cborsec encode <in.json> <out.cbor>`

解析标准 JSON 文件（支持 64 位有符号整数、有限双精度浮点、布尔、`null`、UTF-8 字符串含 `\"` `\\` `\n` `\r` `\t` `\uXXXX`、数组、对象；对象中若存在重复键返回 `DUPLICATE_KEY`；嵌套超 64 层返回 `DEPTH_LIMIT`；语法错误或文件缺失返回 `INVALID`），将其编码为严格确定性 CBOR（自动将对象键按其规范 CBOR 编码字节序排序）写入 `out.cbor`，返回退出码 `0` 输出单行 JSON：

```json
{"ok":true,"bytes":42,"items":9,"max_depth":3,"sha_fnv":"0123456789abcdef"}
```

其中 `sha_fnv` 为对输出 CBOR 完整字节流计算的 16 位小写十六进制 FNV-1a 64 位校验值。

### 2. `./cborsec decode <in.cbor>`

严格校验并解码 `in.cbor`，通过时返回退出码 `0` 输出单行 JSON：

```json
{"ok":true,"bytes":42,"items":9,"max_depth":3,"sha_fnv":"0123456789abcdef","json":"{\"a\":1,\"b\":[true,null]}"}
```

- `json` 为解码重建的紧凑确定性 JSON 字符串（在仅含标准 JSON 兼容类型时输出，映射按 CBOR 原始规范键序输出；若含纯二进制 Major 2 字节串或非字符串键，则以确定性描述表示）；
- 失败时返回退出码 `1` 并输出 `{"ok":false,"error":"<CODE>"}`，其中 `<CODE>` 为 `NON_CANONICAL`、`DUPLICATE_KEY`、`BAD_UTF8`、`DEPTH_LIMIT` 或 `INVALID`。

## 基准命令 `./cborsec bench`

构造 `20,000` 条多类型嵌套记录执行完整确定性编码与严格解码往返一致性核验（校验逐字节 FNV-1a 哈希一致），并连续执行 `2,000` 个对抗畸形字节流测试（含非最短整型/浮点、不定长流、乱序键、重复键、非法 UTF-8、200 层深嵌套、十亿级虚报长度炸弹及截断尾随垃圾），输出单行 JSON：

```json
{"ok":true,"records":20000,"fuzz_rejected":2000,"roundtrip_ok":true,"checksum":"...","seconds":0.065000,"peak_rss_bytes":16777216}
```

验收指标：`ok == true`、`records == 20000`、`fuzz_rejected == 2000`、`roundtrip_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
