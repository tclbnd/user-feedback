# expbucket

## 命令行

```bash
python3 -B expbucket_check.py <input.json> [...]
```

stdout 为与参数同序的 JSON 数组。退出码 `0` 表示均合法，`1` 表示读取、JSON 或 Schema 错误，`2` 表示无参数。

## 输入

- 顶层 `{name, salt, domains, users, observations, buckets?: 1000, srm_alpha?: 0.0005}`。
- 域 `{id, range, layers}`，层 `{id, salt, experiments}`，实验 `{id, control, arms, guardrails?}`。
- 分组 `{name, range}`，`control` 引用分组名。`range` 为桶空间的半开整数区间，同层分组与各域均互斥。
- 护栏 `{metric, max_degradation, better?: lower|higher}`，默认 `lower`。
- `users` 为唯一用户字符串数组。观测项 `{experiment, arms}`，每实验至多一项，`arms` 按分组名映射到 `{users, metrics}`，`metrics` 值为事件计数。

## 输出

- 报告 `{file, name, valid, error, assignments, experiments}`，无效时 `error` 为非空字符串，末两项为 `null`。
- `assignments` 项 `{user, domain, arms: [{layer, experiment, arm}]}`，依 `user` 排序，组项依 `layer` 排序。
- `experiments` 项 `{id, layer, status, srm, guardrails}`，依 `id` 排序。`status` 为 `NO_DATA|SRM|HALTED|OK`，枚举顺序为优先级。
- `srm` 为 `{users, df, chi2, p_value, mismatch}`，统计量与 p 值分别保留 4、6 位小数。
- `guardrails` 项 `{metric, arm, control_rate, arm_rate, degradation, tripped}`，依 `metric, arm` 排序，小数 6 位。

## 参考口径

分层分桶参照 Tang 等（KDD 2010 §4），采用哈希取模。散列协议为 UTF-8 `salt:user`、SHA-256、64 位无符号大端前缀。域用顶层盐，层用本层盐。
SRM 参照 Fabijan 等（KDD 2019）的 Pearson 拟合优度检验，护栏口径为相对对照组的劣化。
