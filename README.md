# iampolicy · AWS IAM 策略求值

见 AWS IAM User Guide 的 Policy evaluation logic、IAM JSON policy elements（Action、NotAction、Resource、NotResource、Condition）、Condition operators、Multivalued context keys。

## 命令行

```bash
python3 -B iampolicy_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 为参数同序的 JSON 数组。无参数打印用法，退出 `2`。文件、JSON 或 Schema 错误退出 `1`，全合法退出 `0`。

## 输入

- 顶层含非空字符串 `name`、对象 `layers`、非空数组 `requests`。`layers` 只接受 `scp`、`boundary`、`identity`。层值为策略列表，可空。`identity` 必填，另两层缺省或 `null` 时未启用。
- 策略含 `Version: "2012-10-17"` 与 `Statement`（单个语句对象或非空语句列表）。
- 语句含可选 `Sid: str`（默认 `null`）、`Effect: "Allow"|"Deny"`、`Action` 或 `NotAction` 恰一项，`Resource` 或 `NotResource` 恰一项。动作与资源模式为非空字符串或非空字符串列表。
- `Condition` 是可选算子对象，默认 `{}`。基础算子为 `StringEquals`、`StringLike`、`IpAddress`、`Bool`、`NumericLessThan`、`ArnLike`，可加一种修饰符，前缀 `ForAllValues:` 或 `ForAnyValue:`，或后缀 `IfExists`。
- 算子下是条件键到单值或非空值列表的映射。`Bool` 收布尔或 `"true"`、`"false"`，`NumericLessThan` 收数字或十进制数字串，`IpAddress` 收 IPv4/IPv6 地址或 CIDR，其余收字符串。
- 请求含唯一非空 `id: str`、`action: str`（`服务:操作`，无通配符）、非空 `resource: str`、`context`（默认 `{}`，值为字符串或字符串列表）。上下文键按忽略大小写后的值判重。

## 求值

动作模式和条件键忽略大小写，资源区分大小写。动作与资源整串通配，`*` 可跨分隔符，`?` 匹配单字符。条件按 AWS 语义，无集合修饰时匹配任一请求值。IP 忽略主机位。

已启用层取权限交集（空层也参与），显式拒绝优先。

## 输出

- 报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`decisions`、`summary`。输入无效时 `error` 为错误说明，后两项为 `null`。
- `decisions` 与请求同序，项为 `{id: str, decision: str, matched: array, missing: [str]}`。决策枚举为 `Allow`、`ExplicitDeny`、`ImplicitDeny`。
- `matched` 列出该决策全部命中的允许或显式拒绝语句，隐式拒绝时为空。项为 `{layer: str, policy: int, statement: int, sid: str|null}`，下标从 0 起，按层、策略、语句下标升序。
- `missing` 只为隐式拒绝列出缺少 Allow 的层。统一层序为 `scp`、`boundary`、`identity`。
- `summary` 以三个决策名为键，以整数计数为值。
