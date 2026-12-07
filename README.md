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
图中相同三元组视为同一事实。

## 查询

按 W3C SPARQL 1.1 Query Language 第 17、18 节求值。
支持默认图上的 SELECT 查询、题面所列代数及表达式。
函数包括 BOUND、COALESCE、IF、REGEX、STR、LANG、DATATYPE。
聚合包括 COUNT、SUM、AVG、MIN、MAX，可带 DISTINCT。
常量使用绝对 IRI、前缀名、字符串、数值或布尔值。

## 报告

head.vars 是投影名数组，不带问号。
results.bindings 是解的数组，未绑定变量省略。
词项结构同输入；普通字符串省略 datatype。
语言标签用小写。无排序条件时，按图和分支遍历次序输出。

错误格式为 {"error":{"code":"BAD_FIXTURE"}}。
查询错误为 SYNTAX、UNDEFINED_PREFIX、BIND_REBIND、
UNGROUPED_VARIABLE。
