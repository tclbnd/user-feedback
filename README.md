# streamtc

把模型流式输出拆成正文与工具调用事件的命令行解析器，C11，无第三方依赖。

## 构建
- `make`：生成 `streamtc` 与压测数据生成器 `streamgen`
- `make asan`：生成 `streamtc_asan`（AddressSanitizer + UBSan）
- `make test`：编译并运行 `test_tcstream`
- `make bench`：生成 32MB 混合流并报告耗时与峰值内存

## 命令行
`streamtc [--chunk-spec SPEC] [--stats] [INPUT]`，省略 INPUT 时读标准输入。SPEC 为 `N`（固定块长）、`rand:SEED:MAX`（块长随机取 1..MAX）或 `file:PATH`（循环使用文件中以空白分隔的块长），块长 1..16777216。参数非法退出码 2，否则 0。`--stats` 在 stderr 输出一行 JSON 统计。

## 输入约定
开标签必须是 `<tool_call id="ID">`，ID 为 1–64 个 `[A-Za-z0-9_.-]`，不满足时按正文处理。调用体为：可选空白、一个 JSON 对象（RFC 8259，含顶层最多 64 层）、可选空白、`</tool_call>`。

## 输出
stdout 每行一个事件：
- `{"type":"text_delta","text":S}`
- `{"type":"tool_start","id":ID,"index":K}`，K 从 0 计
- `{"type":"tool_arg_delta","id":ID,"delta":S}`
- `{"type":"tool_end","id":ID,"index":K}`
- `{"type":"error","id":ID,"code":C,"offset":O}`

正文中的非法 UTF-8 按最大非法子序列替换为 U+FFFD，与 Python `bytes.decode("utf-8", "replace")` 一致。参数以紧凑形式输出：去掉结构空白，数字与字面量原样；字符串先反转义，再只转义 `"`、`\` 和 U+0000–U+001F（`\b \f \n \r \t`，其余为小写 `\u00xx`），其他字符输出 UTF-8。

同一输入在任意切分下，把相邻的同类增量（同一 id 的参数增量）拼接后，事件序列必须逐字节相同。

## 错误
C 取 `bad_json`（语法错误、非法 UTF-8、未转义控制字符、坏转义、孤立代理项、对象后多余内容）、`too_deep` 或 `unterminated`（输入结束时调用未完成，O 为输入总长）。其余情况 O 为第一个使调用体不可能再合法的字节的 0 基偏移。出错前已输出的参数增量保留；从出错字节起丢弃输入直到下一个 `</tool_call>`，之后回到正文，不输出 `tool_end`。

## 指标
32MB 混合流、块长 1..1024 随机：CPU 吞吐 ≥ 20MB/s，峰值 RSS ≤ 24MB。`streamtc_asan` 在各种切分和畸形输入下零报告，`leaks --atExit` 零泄漏。
