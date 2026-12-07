# bitempmem

`python3 -B bitempmem_check.py <input.json> [...]`
stdout 为同序 JSON 数组。退出 0 成功、1 输入错误、2 缺参数。

## 输入

`{name,half_life:int>0,operations:array}`
共有 `op,entity,attr`。整数时刻，半开区间，null 上界无穷。
`assert:tx,valid_from,valid_to,source,value,authority=0,confidence=1`
`retract:tx,valid_from,valid_to,source=null`（不限来源）。
`query:at_valid,as_of_tx`，`history:as_of_tx`，`audit` 无附加字段。
`as_of_tx` 缺省或 null 为最新。

## 输出

`{file,name,valid,error,results}`，无效时 `results=null`。
每项含 `op,ok,error_code`，拒绝时仅这三项。
`assert:id,superseded`，`retract:superseded`。ID 从 1 起，`superseded` 升序。
`query:value,source,valid:[from,to],tx_from,effective_conf,candidates`。
无匹配时数量为 0，其余为 null。
`history.rows:id,value,source,valid_from,valid_to,tx_from`。
历史按起点、来源、事务、ID 升序。`audit` 加 `tx_to`，按 ID 升序。
置信度按 `at_valid-valid_from` 半衰，`round(…,6)`。
择优键 `-authority,-effective_conf,-tx_from,source,id`。
拒绝码 `NON_MONOTONIC_TX`、`BAD_INTERVAL`、`BAD_CONFIDENCE`。

双时态参照 Snodgrass 时态 SQL §12.10。
