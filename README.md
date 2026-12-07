# gitdag · 提交图祖先、合并基与修订范围求值

依据 git-merge-base(1)（DESCRIPTION、DISCUSSION、`--all`、`--octopus`、`--independent`、`--is-ancestor`）、git-rev-list(1)（Commit Limiting 中的 `--ancestry-path`、`--first-parent`）与 gitrevisions(7)（SPECIFYING REVISIONS、SPECIFYING RANGES）。

## 命令行

```bash
python3 -B gitdag_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，任一文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空 `name`、非空 `commits` 与非空 `queries`。
- `commits` 每项 `{id, parents: [], time}`：`id` 只含字母、数字、`_`、`-` 且唯一；`parents` 按父序排列，须引用本文件中存在的其他提交且不重复；`time` 为非负整数（允许与拓扑不一致）。提交图必须无环。
- 修订号 `<rev>` 为提交 `id` 后接零个或多个 `^<n>`、`~<n>` 后缀，含义同 gitrevisions(7)；解析不到提交即为 Schema 错误。
- `queries` 每项含 `op`，布尔开关缺省为 `false`：
  - `is_ancestor`：`{a, b}`，`a` 是 `b` 本身或其祖先时为真。
  - `merge_base`：`{commits: [<rev>, ...] 至少 2 个, all, octopus}`，含义同对应命令行选项。
  - `independent`：`{commits: [<rev>, ...] 至少 1 个}`。
  - `rev_list`：`{spec, ancestry_path, first_parent}`，`spec` 为空格分隔的 `<rev>`、`^<rev>`、`<rev>..<rev>`、`<rev>...<rev>`；`ancestry_path` 要求 spec 至少有一个排除端。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, results}`；无效时 `valid` 为 `false`，`error` 为非空字符串，`results` 为 `null`。
- `results[i]` 为 `{op, result}`：`is_ancestor` 给 `bool`，其余给提交 `id` 列表；`merge_base` 未开 `all` 时只保留排序后的第一个。
- 所有列表按本仓库约定排序：子提交一定排在它在列表内的祖先之前；此外同时可输出的提交里 `time` 大者在前，再按 `id` 升序。
