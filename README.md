# ednparse

`python3 -B ednparse_check.py [--json] <fixture.json>`
Python 3.9+，仅标准库，输出 UTF-8 JSON；退出码 0 全部成功，1 有失败或 fixture 非法，2 用法错误。

## Input

fixture 为 `{documents:[{id,edn}]}`，id 为互异的非空字符串，
edn 为可含零到多个顶层元素的 EDN 文本。

## Output

`{documents,ok,failed}`，按输入顺序，成功项为 `{id,values}`，
失败项为 `{id,error:{code,line,col}}`，行列从 1 计，指向出错元素或未闭合定界符起点。
元素为 `{type,value}`，type 取 nil、boolean、string、char、symbol、keyword、
integer、bigint、float、decimal、list、vector、map、set、inst、uuid、tagged。
nil 为 null；keyword 不含冒号；integer、bigint 为 JSON 整数，float 为 JSON 浮点；
decimal 为保留标度的定点字符串；list、vector、set 为元素数组，map 为 `[key,val]` 数组，均保持原序；
inst 为 UTC 的 `YYYY-MM-DDTHH:MM:SS[.f]Z`（小数去尾零），uuid 为小写；
其余标签为 `{type,tag,value}`。被丢弃元素也须合法。
map 的键与 set 的元素不得等价：integer 与 bigint 按数值比较；float、decimal 各自按数值比较，
彼此及与整数不等价；list 与 vector 逐项等价即等价；map、set 不计顺序；inst 按时刻比较；
其余须类型与值相同。

## Errors

code 取 BAD_FIXTURE、UNEXPECTED_EOF、UNMATCHED_DELIM、MISSING_ELEMENT、BAD_STRING、
BAD_CHAR、BAD_NUMBER、BAD_SYMBOL、BAD_KEYWORD、BAD_TAG、BAD_INST、BAD_UUID、
ODD_MAP、DUPLICATE_KEY、DUPLICATE_ELEMENT；每份文档只报首个错误，fixture 非法时只输出该 error。

依据 EDN Specification（edn-format/edn）；#inst 按 RFC 3339，#uuid 为 8-4-4-4-12 形式。
