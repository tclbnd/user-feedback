# datalog — 零依赖分层 Datalog 关系推理与半朴素不动点求解引擎

## 概览

`datalog` 是纯 C++17 实现的零外部依赖分层 Datalog（Stratified Datalog）推理引擎，支持关系事实库、多谓词连接规则、分层否定（`NOT`）、比较约束、规则安全性与可分层性静态检查、半朴素增量不动点求值及确定性查询输出。

## 构建与运行

```bash
make all
./datalog eval <program.dl>
./datalog bench
make test
make asan
```

## 程序脚本协议（`./datalog eval <program.dl>`）

每行一条语句（忽略空行和 `#` 注释），关系谓词名称为小写字母开头的标识符 `[a-z][a-z0-9_]*`，变量为大写字母开头的标识符 `[A-Z][A-Za-z0-9_]*`（`_` 表示匿名通配变量），常量可为 64 位有符号整数或双引号括起的 ASCII 字符串 `"..."`（不含引号与换行）。同一谓词在整份程序中必须始终保持相同的元数（`arity >= 1`）。

### 支持语句

1. **事实声明**：
   `FACT pred(c1, c2, ...).`
   向谓词 `pred` 添加一条由常量组成的元组（重复事实自动去重）。
2. **推导规则**：
   `RULE head(t1, t2, ...) :- lit1, lit2, ... .`
   其中 `lit` 可为：
   - 正向关系字面量：`p(a1, a2, ...)`；
   - 否定关系字面量：`NOT p(a1, a2, ...)`；
   - 比较约束：`a == b`、`a != b`、`a < b`、`a <= b`、`a > b`、`a >= b`（整数按数值比较，字符串按字典序比较，跨类型比较永假）。
   - **安全性（Range Restriction）要求**：规则头中的所有非匿名变量、所有否定字面量中的所有变量（允许匿名 `_`）、以及所有比较约束中的变量，都必须至少在规则体的一个**正向关系字面量**中出现；匿名通配符 `_` 不得出现在规则头或比较约束中。违反安全性须返回退出码 `1` 输出 `{"ok":false,"error":"UNSAFE_RULE"}`。
   - **可分层性（Stratification）要求**：依赖图中任意负依赖边不得位于强连通分量（环）内；若存在经过 `NOT` 的递归环，须返回退出码 `1` 输出 `{"ok":false,"error":"UNSTRATIFIABLE"}`。
3. **查询声明**：
   `QUERY pred`
   声明在全部层求值收敛后输出谓词 `pred` 的结果（可出现多条 `QUERY`）。若查询的谓词从未在事实或规则中出现，视为空关系输出空数组。

### 输出格式与错误处理

合法程序求解完成后，按 `QUERY` 声明顺序对每条查询输出一行 JSON（退出码 `0`）：

```json
{"ok":true,"predicate":"reach","count":3,"hash":"...","tuples":[[1,2],[1,3],[2,3]]}
```

- `tuples` 按各列值严格升序字典序排列（每列整型排在字符串前，同型按数值/字典序比较），严格去重；
- `hash` 为对排序后的 `tuples` 序列化文本计算的 16 位小写十六进制 FNV-1a 64 位哈希；
- 若程序语法非法、元数不一致、文件不存在或无有效语句，返回退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。

## 基准命令 `./datalog bench`

构造内置 3 层分层 Datalog 推理程序（包含 1,500+ 基础节点/边/权限事实、传递闭包、双向可达交集、以及 2 层否定补集推理），推导超过 `120,000` 条全新事实，校验补集恒等式（`reachable + unreachable == all_nodes`）与排序结果确定性哈希，输出单行 JSON：

```json
{"ok":true,"strata":3,"derived_facts":...,"complement_ok":true,"checksum":"...","seconds":0.085000,"peak_rss_bytes":18874368}
```

验收指标：`ok == true`、`strata >= 3`、`derived_facts >= 120000`、`complement_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
