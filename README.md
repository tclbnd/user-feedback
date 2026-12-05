# slotroute · Redis Cluster 槽位路由

按 [Redis Cluster Specification](https://redis.io/docs/latest/operate/oss_and_stack/reference/cluster-spec/) 回放槽位路由、重分片重定向与纪元传播，见 Key distribution model、Hash tags、Redirection and resharding、ASK redirection、Multiple keys operations、Configuration epoch、Hash slots configuration propagation 与 Configuration epoch conflicts resolution algorithm；`SETSLOT` 语义见 [CLUSTER SETSLOT](https://redis.io/docs/latest/commands/cluster-setslot/)。

## 命令行

```bash
python3 -B slotroute_check.py <case1.json> [case2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 为按参数顺序排列的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空字符串 `name`、非空数组 `nodes` 与 `ops`，可选 `keys`（默认 `[]`，初始存于槽的属主）。
- `nodes[]` 含唯一 `id`（40 位小写十六进制）、`config_epoch`（非负整数，默认 `0`）、`slots`（`[首槽, 末槽]` 闭区间列表，默认 `[]`，槽号 0–16383 且全集群不重复）。
- `ops[]` 依次执行，`op` 取 `COMMAND {node, keys}`（键列表非空）、`ASKING {node}`、`MIGRATE {slot, to}`、`MOVEKEY {key}`、`SETSLOT {slot, node}`、`CLAIM {node, config_epoch, slots}`。
- `MIGRATE` 把属主标为 MIGRATING、`to` 标为 IMPORTING，槽须有属主且未在迁移；`MOVEKEY` 把源上的键搬到目标；`SETSLOT` 即 `CLUSTER SETSLOT <slot> NODE <node>`；`CLAIM` 为节点心跳宣告的纪元和槽位。

## 口径

- 槽号按键的 UTF-8 字节计算，节点均视为主节点。
- 初始化及每次 `CLAIM`、`SETSLOT` 后消解纪元冲突，多组冲突按纪元升序处理至互不相同。

## 输出

- 报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`replies`、`current_epoch: int`、`nodes`、`migrations`。无效时后四项均为 `null`。
- `replies` 与 `COMMAND` 一一对应，每项 `{reply, slot: int|null, node: str|null}`，`reply` 取 `OK`、`MOVED`、`ASK`、`TRYAGAIN`、`CROSSSLOT`、`CLUSTERDOWN`。`node` 为执行节点或重定向目标，`CROSSSLOT` 两项为 `null`，`TRYAGAIN`、`CLUSTERDOWN` 的 `node` 为 `null`。
- `nodes` 按 `id` 升序，每项 `{id, config_epoch, slots}`，`slots` 为升序合并的 `[首槽, 末槽]` 列表；`migrations` 按槽升序，每项 `{slot, from, to}`。
