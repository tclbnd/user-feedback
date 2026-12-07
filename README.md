# sparqlbg

    python3 sparqlbg_check.py <fixture.json> [--json]

Python 3.9+ 标准库，UTF-8 输入和单行 JSON 输出。
成功退出 0，数据错误退出 1，用法错误退出 2。

## 夹具

根对象包含 query 字符串与 triples 三元组数组。
每个三元组为 [主语, 谓词, 宾语]，词项为 JSON 对象。
词项的 type 为 uri、bnode 或 literal，value 为字符串。
uri 用完整 IRI，bnode 用不带前缀的标识，literal 可带
datatype 或 xml:lang；空白节点标识只在当前图有效。
图中相同三元组视为同一事实；重复输入三元组只保留一次图事实。

## 查询

按 W3C SPARQL 1.1 Query Language 第 17、18 节的代数与表达式规则求值，
支持默认图上的 SELECT 查询。

- 前言支持 `PREFIX`（含默认前缀 `:`）和 `BASE`；未声明前缀返回
  `UNDEFINED_PREFIX`。常量支持绝对 IRI、前缀名、`a`（rdf:type）、
  字符串、数值、布尔值及 `_:label` 空白节点。
- 基本图模式支持变量/常量、同变量连接、`;` 谓词链和 `,` 对象列表，
  可按共享变量串联机构、人员与任职关系的多跳查询。
- 投影支持 `SELECT *`、普通变量、`?x AS ?alias`、
  `(expression AS ?alias)` 与 `DISTINCT`；无 `DISTINCT` 时保留代数解重数。
- 图模式可组合 `FILTER`、`BIND`、`OPTIONAL`、`UNION`、`MINUS`，
  以及 `FILTER EXISTS` / `FILTER NOT EXISTS`。`UNION` 保留袋式并集重数，
  `OPTIONAL` 执行左连接，`MINUS` 按共享变量相容性做差集。
- 表达式支持比较、算术、`&&`、`||`、`!`、括号和 `IN`；函数包括
  BOUND、COALESCE、IF、REGEX、STR、LANG、DATATYPE，以及常用字符串和
  数值函数。未绑定/求值错误按 SPARQL 错误与三值布尔规则处理。
- 聚合包括 COUNT、SUM、AVG、MIN、MAX，可带 DISTINCT；支持
  `GROUP BY`、组后 `HAVING`、多键 `ORDER BY`（ASC/DESC）、
  `LIMIT` 和 `OFFSET`。

## 报告

head.vars 是投影名数组，不带问号。
results.bindings 是解的数组，未绑定变量省略。
词项结构同输入；普通字符串省略 datatype。
语言标签用小写。无排序条件时，按图和分支遍历次序输出。

错误格式为 {"error":{"code":"BAD_FIXTURE"}}。
查询错误为：

- `SYNTAX`：非法 SPARQL 句法或无法分词。
- `UNDEFINED_PREFIX`：使用了未通过 `PREFIX` 声明的前缀。
- `BIND_REBIND`：投影输出名重复，或同一作用域内重复 `BIND` 同一变量。
- `UNGROUPED_VARIABLE`：聚合查询的投影、HAVING 或排序引用了既非分组键、
  也不在聚合参数内的变量。
