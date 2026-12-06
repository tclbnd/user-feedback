# csssel

## CLI

`python3 csssel_check.py <fixture.json> [--json]`
Python 3.9+。输入为 UTF-8 JSON，标准输出为 JSON。
退出码 0 表示已执行查询，单条语法错误随结果返回。
退出码 1 表示输入文件错误，2 表示命令行参数错误。

## Input

顶层为 `{"dom": element, "selectors": ["..."]}`。
元素必填 `tag`、`id`（非空字符串，`id` 在树内唯一）。
可选 `classes` 为字符串数组，`attributes` 为字符串映射。
可选 `children` 按文档顺序列出元素、文本或注释。
文本可写成字符串或 `{"text":"…"}`，注释写成 `{"comment":"…"}`。
属性表优先，未显式提供时由 `id` 和 `classes` 补 `id` 和 `class`。
轻 DOM 无命名空间，标签、属性名和值默认区分大小写。
每项查询传入一个复合或复杂选择器，逻辑伪类内可使用列表。

## Output

`{"results":[{"selector":"p","ids":["n1"],"specificity":[0,0,1]}]}`
结果保留输入顺序。命中 ID 按文档前序排列，每个元素只出现一次。
查询错误项为 `{"selector":"...","error":"..."}`。
`SYNTAX` 表示语法不成立，`UNSUPPORTED` 表示伪类或伪元素不支持。
`BAD_NTH` 表示位置表达式有误，`NESTED_HAS` 表示非法嵌套。
文件、文档结构或查询字段错误返回 `{"error":"BAD_FIXTURE"}`。

## Standards

按 W3C Selectors Level 4 的 §4、§6、§13–16 解释上述查询。
词法依据 CSS Syntax Module Level 3 的 §4、§6。

## Implemented subset

`selector.py` 是无第三方依赖的自包含实现，一次 `evaluate` 调用会构建一次文档树，
所有查询共用同一棵树；结果顺序恒为输入查询顺序，命中 id 恒为文档前序。

- 简单选择器：类型、`*`、`#id`、`.class`；属性选择器支持
  `=`、`~=`、`|=`、`^=`、`$=`、`*=` 与 `i`/`s` 标志。
  标识符、属性名和字符串值按 CSS Syntax Level 3 词法解码转义
  （如 `#\66 oo` 等价 `#foo`、`.\31 23` 等价 `.123`），并接受非 ASCII。
  轻 DOM 无命名空间，标签、属性名与值默认大小写敏感，`i` 仅做 ASCII 大小写折叠。
- 组合子：后代（空白）、子代 `>`、相邻兄弟 `+`、后续兄弟 `~`。
  文本节点与注释不参与元素兄弟位置和 `:nth-*` 计数；`||` 列组合子返回 `UNSUPPORTED`。
- 结构伪类：`:root`、`:empty`（任何子节点——元素、文本、注释——都使元素非空）、
  `:first-child`、`:last-child`、`:only-child`、`:first-of-type`、
  `:last-of-type`、`:only-of-type`；以及
  `:nth-child`、`:nth-last-child`、`:nth-of-type`、`:nth-last-of-type`
  的完整 `An+B`（`odd`/`even`、整数、`n` 系数、带符号偏移与各处空白）和
  Level 4 的 `of <complex-selector-list>` 过滤子句；位置表达式非法返回 `BAD_NTH`。
- 带参数逻辑条件：`:is()`、`:where()`、`:not()` 接受复杂选择器列表；
  `:has()` 接受相对选择器列表，项可带前导 `>`、`+`、`~` 或隐式后代。
  `:has()` 参数内再出现 `:has()`（含经由 `:is/:not` 嵌套）返回 `NESTED_HAS`；
  未知伪类/伪元素返回 `UNSUPPORTED`，词法不成立返回 `SYNTAX`。
- 特异度为 `[A, B, C]`（ID；类/属性/伪类；类型/伪元素），可直接按元组比较：
  `:where()` 与其参数恒为 0；`:is()`、`:not()`、`:has()` 取参数列表的最大特异度；
  `:nth-*(An+B of S)` 在伪类自身的 `(0,1,0)` 上叠加 `S` 列表的最大特异度；
  组合子不贡献特异度。

`tests/test_basic.py` 锁定既有规则的重放；`tests/test_strict.py` 锁定
`fixtures/strict_csssel.json` 的完整 golden 与上述诊断、转义和边界语义。

