# crdttext

## CLI

`python3 -B crdttext_check.py <case.json> [case.json ...]`

读取 UTF-8，按参数顺序输出 JSON 数组。
退出码 `0` 为全有效，`1` 为有无效文件，`2` 为无参数。

## 输入

- `{name, replicas, ops, deliveries}`，名称非空。
- `replicas` 为无重复非空数组，名称匹配 `[a-z0-9]{1,16}`。
- 操作均有唯一 `id` 与 `type`，ID 为 `clock@replica`，时钟为正整数。
- `insert` 含 `after`（插入 ID 或 `null`）、`char`（Unicode 标量）。
- `delete` 含 `target`（插入 ID）。
- `mark` 含 `mark,value,start,end`。样式是 `bold/italic/link`，值分别为 `true/true/非空字符串`，均可用 `null`。
- 端点为 `{id,side}`（`before/after`）或 `null`（文首/末）。
- `deliveries` 将副本映射到操作 ID 数组，缺省为空。

## 输出

- `{file,name,valid,error,converged,replicas}`，`file` 为文件名。
- 有效时 `error:null`。无效时后两项为 `null`，缺名称用文件名主干。
- 按输入顺序给出副本 `{replica,text,spans,clock,pending}`。
- `spans` 为 `{text,marks}` 数组，`clock` 为回放时钟，`pending` 为待应用操作数。

## 错误码

`BAD_SCHEMA`、`BAD_ID`、`UNKNOWN_REPLICA`、`DUPLICATE_ID`、`UNKNOWN_OP`、`BAD_REF`、`CLOCK_ORDER`。
依据 [RGA](https://doi.org/10.1016/j.jpdc.2010.12.006) 与 [Peritext](https://www.inkandswitch.com/peritext/)。
