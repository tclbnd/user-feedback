# retenet

`python3 retenet_check.py [--json] <fixture.json>`
读 UTF-8 JSON，默认也输出 JSON。成功 0，数据错误 1，用法错误 2。

## Input

根对象含 `rules` 与按序回放的 `ops`，均为数组。
规则为 `{id,salience?,when,then?}`，优先级默认 0，动作默认空。
`when` 非空，条件为 `{kind,where?,not?}`，默认空过滤、正条件。
属性用 JSON 标量，布尔值与数字有别。`where` 中 `$名` 表示变量。
`@id` 匹配事实 ID，同名变量要求等值；否定条件不向外绑定。
`then` 支持事实动作，`id` 或 `attrs` 的值可引用已绑定变量。
`assert` 用 `{op,id,kind,attrs?}`，`modify` 用 `{op,id,attrs?}` 并合并属性。
`retract` 用 `{op,id}`。`run` 用 `{op,limit?}`，默认 1000 步。

## Output

`fired` 为 `{rule,facts,recency}` 数组，后两项按正条件次序。
`facts` 按 ID 升序，每项为 `{id,kind,attrs,recency}`，时间标签从 1 起。
`stats` 包含 `alpha_nodes`、`alpha_items`、`alpha_checks`、
`beta_nodes`、`beta_tokens`，依次计 Alpha 记忆、其条目、累计字面检查、
Beta 节点和其当前输出元组。根节点不计。

议程按 salience、去重降序时间标签向量、specificity 降序，规则 ID 升序。
向量同前缀时长者优先。同规则再平分按正条件次序的时间向量升序。
specificity 为条件数加 where 字段总数。

`error.code` 为 `BAD_FIXTURE / BAD_RULE / BAD_OPERATION /
DUPLICATE_FACT / UNKNOWN_FACT / STEP_LIMIT`，超步保留已执行结果。

依据 [Forgy, Rete (1982)](https://doi.org/10.1016/0004-3702(82)90020-0)。
