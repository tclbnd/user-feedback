# ragfilter — RAG 混合检索元数据过滤三值求值、化简与安全下推规划器

## 运行入口

```bash
python3 -B ragfilter_check.py fixtures/basic_ragfilter.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`ragfilter` 包需导出：
- `FilterSchemaError(ValueError)`：过滤表达式、能力配置、正则或文档 Schema 违规时抛出。
- `evaluate_filter(expr, meta)`：在单条文档元数据字典上按 Kleene 三值逻辑求值，返回 `"TRUE" | "FALSE" | "UNKNOWN"`。
- `plan_filter(expr, capabilities)`：对过滤表达式执行否定下推、区间折叠、空集短路与安全下推拆分，返回查询计划字典。
- `execute_filter(expr, capabilities, documents)`：生成查询计划并执行两阶段（下推候选 + 残留复核）过滤，返回计划与命中 ID 列表。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 规范细节

### 1. 过滤表达式语法（Schema 违规抛 `FilterSchemaError`）
- 逻辑节点：
  - `{"op": "and", "args": [expr, ...]}`：`args` 为非空表达式列表。
  - `{"op": "or", "args": [expr, ...]}`：`args` 为非空表达式列表。
  - `{"op": "not", "arg": expr}`。
- 原子谓词节点（`field` 须为非空无空白字符串）：
  - `eq`, `ne`：带 `value`（仅允许 `str | int | float | bool`，拒绝 `None`/`list`/`dict`/`NaN`/`Inf`）。
  - `gt`, `gte`, `lt`, `lte`：带 `value`（仅允许有限数值 `int | float`（**拒绝 `bool`**）或 `str`）。
  - `in`：带非空列表 `values`（元素仅允许 `str | int | float | bool`，拒绝 `None` 及非有限浮点）。
  - `exists`：仅含 `field`（不得带额外未知键）。
  - `regex`：带有效正则表达式字符串 `pattern`（编译失败抛 `FilterSchemaError`）。
  - `contains`：带 `value`（仅允许 `str | int | float | bool`，拒绝 `None` 及非有限浮点）。

### 2. Kleene 三值逻辑求值（`evaluate_filter`）
- 数值严格区分布尔：`bool` 仅与 `bool` 兼容；`int`/`float` 互相兼容（如 `5 == 5.0`）；`str` 仅与 `str` 兼容。
- 原子求值规则：
  - `exists`：当 `field in meta and meta[field] is not None` 返回 `"TRUE"`，否则 `"FALSE"`（从不返回 `"UNKNOWN"`）。
  - 其余原子当 `field not in meta or meta[field] is None` 时一律返回 `"UNKNOWN"`。
  - `eq`/`ne`/`gt`/`gte`/`lt`/`lte`：字段值与 `value` 类型不兼容时返回 `"UNKNOWN"`；兼容时按数学/字典序比较返回 `"TRUE"` 或 `"FALSE"`。
  - `in`：若存在与字段值兼容且相等的项返回 `"TRUE"`；否则若 `values` 中至少有一项与字段值类型兼容返回 `"FALSE"`；若全不兼容返回 `"UNKNOWN"`。
  - `regex`：仅当字段值为 `str` 时用 `re.search(pattern, val)` 返回 `"TRUE"`/`"FALSE"`；否则 `"UNKNOWN"`。
  - `contains`：仅当字段值为 `list` 时检查是否存在与 `value` 类型兼容且相等的元素返回 `"TRUE"`/`"FALSE"`；否则 `"UNKNOWN"`。
- 三值逻辑组合：
  - `not`: `TRUE -> FALSE`, `FALSE -> TRUE`, `UNKNOWN -> UNKNOWN`。
  - `and`: 任一 `FALSE -> FALSE`；全 `TRUE -> TRUE`；否则 `UNKNOWN`。
  - `or`: 任一 `TRUE -> TRUE`；全 `FALSE -> FALSE`；否则 `UNKNOWN`。
- 文档过滤仅保留 `evaluate_filter(expr, doc["meta"]) == "TRUE"` 的文档！

### 3. 代数化简、数值区间折叠与矛盾短路（`plan_filter`）
- `capabilities`：字典，含：
  - `indexed_fields`：字符串列表（允许为空）。
  - `supported_ops`（可选，默认 `["eq", "ne", "gt", "gte", "lt", "lte", "in", "exists"]`）：支持下推的原子操作符子集。
- 优化流程（保持与三值求值语义等价）：
  1. **De Morgan 否定下推**：`not(and(...)) -> or(not ...)`, `not(or(...)) -> and(not ...)`, `not(not(x)) -> x`；叶子比较三值等价反转：`not(eq) -> ne`, `not(ne) -> eq`, `not(gt) -> lte`, `not(gte) -> lt`, `not(lt) -> gte`, `not(lte) -> gt`。`not(exists)` / `not(in)` / `not(regex)` / `not(contains)` 保留 `not` 包装。
  2. **扁平化与规范排序**：嵌套 `and` 拍平、嵌套 `or` 拍平，按确定性键去重排序。
  3. **同 `and` 内同字段矛盾检测与数值区间折叠**：
     - 对同一字段的所有数值比较（`gt`/`gte`/`lt`/`lte`/`eq`）求交区间 `(lo, lo_inc, hi, hi_inc)`：
       - 若 `lo > hi` 或 (`lo == hi` 且 `not (lo_inc and hi_inc)`) -> **恒假 `unsatisfiable`**（如 `x > 10 AND x <= 10` 或 `x == 5 AND x == 6`）！
       - 若 `lo == hi` 且 `lo_inc and hi_inc` -> 折叠为单个 `{"op": "eq", "field": f, "value": lo}`！
       - 否则保留收紧后的最多一条下界与一条上界（例如 `x >= 10 AND x > 5` 仅保留 `x >= 10`）。
     - 显式矛盾检查（同 `and` 内）：
       - 存在 `eq(f, v)` 与 `ne(f, v)`（类型兼容且等值）-> 恒假！
       - 存在两个类型不兼容的 `eq(f, v1)` 与 `eq(f, v2)`，或 `eq(f, v)` 与区间不兼容 -> 恒假！
       - 存在 `eq(f, v)`（数值）且同时有 `ne(f, v2)` 但 `v != v2` 则可保留；若 `ne(f, v)` 命中了等值 `eq(f, v)` -> 恒假！
       - 存在 `exists(f)` 与 `not(exists(f))` -> 恒假！
       - 存在 `not(exists(f))` 与任何要求 `f` 非空才会为 `TRUE` 的正原子（如 `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `regex`, `contains` 及其 `not` 包装，因为缺失时求值必为 `UNKNOWN` 不可能为 `TRUE`） -> 恒假！
     - 对 `or`：剔除所有恒假分支；若所有分支皆恒假则整个 `or` 恒假；若只剩 1 个非恒假分支则脱去 `or`。
     - 对 `and`：若任一分支恒假则整个 `and` 恒假；若只剩 1 个分支则脱去 `and`。
  4. **安全下推拆分**：
     - 递归判定节点是否完全可下推：
       - 原子节点：`node["op"] in supported_ops and node["field"] in indexed_fields`；
       - `not` 节点：子节点可下推；
       - `and`/`or` 节点：全部子节点均须可下推。
     - 若整体 `unsatisfiable`：返回 `{"short_circuit_empty": true, "pushdown": null, "residual": null}`。
     - 否则将顶层表达式视为合取项列表（若顶层为 `and` 取其 `args`，否则取 `[root]`）：
       - 拆分为 `push_items`（完全可下推项）和 `res_items`（含不可下推原子的项，例如包含不可下推分支的整棵 `or` 子树必须整体归入 `res_items`）。
       - `pushdown`：空列表为 `null`，单项取该项，多项包为 `{"op": "and", "args": push_items}`；`residual` 同理。
     - 返回 `{"short_circuit_empty": false, "pushdown": ..., "residual": ...}`。

### 4. 两阶段执行（`execute_filter`）
- `documents` 为列表，每项含唯一非空字符串 `id` 与字典 `meta`。
- 若 `plan["short_circuit_empty"]` 为 `true`：`candidate_ids = []`, `matched_ids = []`。
- 否则：
  - `candidate_ids`：若 `pushdown is None` 为所有文档 `id`（按原序），否则为 `evaluate_filter(pushdown, doc["meta"]) == "TRUE"` 的文档 `id`（按原序）。
  - `matched_ids`：若 `residual is None` 等于 `candidate_ids`，否则从候选文档中保留 `evaluate_filter(residual, doc["meta"]) == "TRUE"` 的 `id`（按原序）。
- 返回 `{"plan": plan, "candidate_ids": candidate_ids, "matched_ids": matched_ids}`。

### 5. 用例格式
顶层含非空字符串 `name` 与非空列表 `operations`，支持：
- `{"op": "eval", "filter": {...}, "meta": {...}}` -> `{"op": "eval", "result": "TRUE"|"FALSE"|"UNKNOWN"}`
- `{"op": "plan", "filter": {...}, "capabilities": {...}}` -> `{"op": "plan", "plan": {...}}`
- `{"op": "execute", "filter": {...}, "capabilities": {...}, "documents": [...]}` -> `{"op": "execute", "plan": {...}, "candidate_ids": [...], "matched_ids": [...]}`
