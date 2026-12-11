# earley — 零依赖通用上下文无关文法解析与共享森林派生树计数引擎

## 概览

`earley` 是纯 C++17 实现的零外部依赖通用上下文无关文法（CFG）解析器，基于 Earley 列表算法（含 Aycock–Horspool 可空产生式处理）与共享压缩语法森林（SPPF），支持任意左递归、右递归、多层空产生式、精确歧义派生树计数、推导环无限歧义判定以及最远失败位置报告。

## 构建与运行

```bash
make all
./earley parse <grammar.txt> <tokens.txt>
./earley bench
make test
make asan
```

## 文法与词元协议（`./earley parse <grammar.txt> <tokens.txt>`）

### 文法文件 `grammar.txt`

每行一条指令（忽略空行与 `#` 注释）：
- `START <NonTerminal>`：声明起始非终结符（整份文法必须且仅出现一次）；
- `RULE <LHS> -> <sym1> <sym2> ...`：声明一条产生式，右部由空格分隔的一个或多个符号组成；
- `RULE <LHS> -> EPS`：声明空产生式（推导出空串）；
- **符号命名规则**：
  - 非终结符（NonTerminal）：大写字母开头的标识符 `[A-Z][A-Za-z0-9_]*`（不得使用保留字 `EPS`、`START`、`RULE`）；
  - 终结符（Terminal）：非空白字符串，且不以大写字母开头，且不得等于 `->`；
  - 完全相同的重复产生式自动去重。
- 若文法文件不存在、缺少或重复声明 `START`、无任何产生式、或存在非法语句，返回退出码 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

### 词元文件 `tokens.txt`

空白字符（空格、制表符、换行）分隔的终结符序列。允许空文件（表示长度为 `0` 的空输入串，当且仅当起始非终结符可推导出空串时接受）。若词元文件不存在，返回退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。

### 解析输出格式（单行 JSON，退出码 `0`）

1. **合法接受**：
   ```json
   {"ok":true,"accepted":true,"trees":"14","cyclic":false,"forest_nodes":42}
   ```
   - `trees`：以十进制字符串形式输出起始符号推导该输入串的全部不同派生树精确总数（支持任意精度大整数，不得在 64 位处静默溢出）；
   - `cyclic`：当且仅当该输入串的合法派生森林中存在可抵达的推导环（例如单位环 `A -> B, B -> A` 或可空循环导致存在无穷多棵合法派生树）时为 `true`，此时 `trees` 输出 `"INF"`，解析器必须正常终止不得死循环或栈溢出；
   - `forest_nodes`：构建出的共享语法森林节点数（正整数）。
2. **语法拒绝**：
   ```json
   {"ok":true,"accepted":false,"error_pos":3,"trees":"0","cyclic":false}
   ```
   - `error_pos`：首个无法继续合法匹配的词元位置（从 `0` 开始计数；若全部已读词元均存在合法前缀但未达到起始符号完整接收状态，则 `error_pos` 等于输入词元总数 `len(tokens)`）。

## 基准命令 `./earley bench`

内置至少 `60` 份混合文法与词元输入（总词元数 `>= 12,000`），涵盖高歧义表达式文法（校验精确卡特兰数 `C_14 = 2674440`、`C_19 = 1767263190`、`C_24 = 1289904147324` 等）、含多层可空修饰与左递归的长序列嵌套结构（单句 `>= 300` 词元）、非法输入最远位置定位以及循环文法无穷歧义识别，输出单行 JSON：

```json
{"ok":true,"cases":60,"total_tokens":15000,"catalan_ok":true,"cycle_ok":true,"seconds":0.065000,"peak_rss_bytes":16777216}
```

验收指标：`ok == true`、`cases >= 60`、`total_tokens >= 12000`、`catalan_ok == true`、`cycle_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
