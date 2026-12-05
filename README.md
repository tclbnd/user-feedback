# unitgraph — Systemd Unit / Drop-in 配置合并与依赖拓扑审计引擎

## 运行入口

```bash
python3 -B unitgraph_check.py fixtures/basic_systemd.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`unitgraph` 包需导出：
- `UnitGraphError(ValueError)`：Unit 语法、文件名或用例 Schema 违规时抛出。
- `parse_unit_text(text)`：将单个 Unit/Drop-in 文本解析为 `(section, key, value)` 指令流列表。
- `merge_unit_with_dropins(unit_name, content, dropins=None)`：合并主文件与 drop-in 覆盖段并展开模板占位符，返回规范化段字典。
- `analyze_units(units, target_units=None)`：执行合并、激活闭包、冲突检查与启动拓扑/环路审计。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 输入 Schema

- 顶层 `name` 为非空字符串，`operations` 为非空列表。
- `merge` 含 `op: "merge"`、`name: str`、`content: str`，以及可选的 `dropins: dict[str, str]`（默认 `null`，表示无覆盖文件）。
- `analyze` 含 `op: "analyze"`、非空 `units`（列表，每项沿用 `merge` 的 `name`、`content`、`dropins`，名称唯一）及可选 `target_units: list[str] | null`（默认 `null`，表示全部 Unit；显式列表非空且只引用已定义 Unit）。
- Unit 支持 `.service`、`.socket`、`.target`、`.timer`、`.mount`。`dropins` 的键为无路径的 `.conf` 文件名。

## 合并与依赖语义

- 遵循 `systemd.syntax(7)` 的段、键值、注释与续行规则，以及 `systemd.unit(5)` 的 drop-in 合并语义。主文件在先，drop-in 按文件名 ASCII 升序应用。
- `[Unit]` 的 `Requires`、`Wants`、`BindsTo`、`PartOf`、`Conflicts`、`After`、`Before` 和 `[Install]` 的 `WantedBy`、`RequiredBy` 按词保序去重。
- `[Service]` 的 `ExecStart`、`ExecStartPre`、`ExecStartPost`、`Environment` 按整行追加。空值清空列表或删除标量；标量取最后赋值。占位符 `%%`、`%n`、`%N`、`%p`、`%i` 依次表示字面百分号、完整 Unit 名、无扩展名的名称、模板前段、实例名。
- 激活依赖来自 `Requires`、`BindsTo`、`Wants`；排序依赖来自激活集内部的 `After` 和 `Before`。

## 输出契约

- `merge` 返回 `{op:"merge", unit:str, sections:dict[str, dict[str, str | list[str]]]}`，段与键均按字母序排列。
- `analyze` 返回 `{op:"analyze", units:dict[str, Sections], activated:list[str], missing_dependencies:[Missing], conflicts:list[list[str]], has_cycle:bool, boot_order:list[str], cycle_nodes:list[str]}`。
- `Missing` 为 `{unit:str, relation:str, target:str, hard:bool}`，`Requires` 和 `BindsTo` 为硬依赖，按 `(unit, relation, target)` 排序去重。
- `units` 的键、`activated` 和 `cycle_nodes` 按名称升序排列。冲突对内部及列表均按字典序，冲突对去重。
- `boot_order` 使用合法拓扑顺序中按字母序最小的序列；存在环时置空，仅将实际在环中的节点写入 `cycle_nodes`。
