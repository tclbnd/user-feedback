# anovastat

带权分组方差分解、效应量与异方差 Welch 检验审计工具。支持最多 4096 个分组编号（`0` 至 `4095`）。构建与运行只需要 Python 3、支持 C11 的 Clang 或 GCC、POSIX 文件接口及 make。以下命令均在项目根目录运行。

```sh
make test
python3 -B anovastat.py gen lots.bin --rows 120 --groups 6 --seed 56 --offset 1000000000
python3 -B anovastat.py audit lots.bin --shard-rows 16
make bench
make asan
make clean
```

## Input

二进制文件使用小端序。24 字节文件头为 `<8sQQ`，依次为 `ANVST01\0`、记录数 `n`、保留字段（固定为 `0`）。其后严格包含 `n` 条记录，每条 24 字节，按 `<ddd` 存放 `(group_id, value, weight)` 三个 float64。文件头 `n == 0`、魔数错误、保留字段非零、数据截断或有额外尾随字节时拒绝。

Python 接口：
- `audit(flat_rows, *, shard_rows=4096)`：接受按 3 个一组的平铺数值序列或原生 `array('d')`（无需文件头），长度须为 3 的正整数倍。
- `audit_file(path, *, shard_rows=4096)`：读取上述二进制文件。

输入合法性规则：
- `group_id` 须为 `[0, 4095]` 内的有限整数；
- `value` 须为有限浮点数；
- `weight` 须为有限非负数（`weight >= 0`）；
- `shard_rows` 须为正整数；
- 权重为 `0` 的记录被彻底忽略，不计入 `positive`、不计入 `active_groups`，不影响任何统计量（但其自身字段仍须通过合法性校验）；
- 至少存在 2 个活跃分组（即至少 2 个不同 `group_id` 各自拥有正权重总和 `W_g > 0`），否则拒绝。

非法输入或读取失败时，CLI 退出码为 `1` 并输出带 `error` 字段的 JSON；Python API 抛出 `ValueError` 或 `OSError`。

## Output

成功时输出 JSON 对象（Python API 返回对应字典）：

- `ok`: `true`
- `n`: 总记录条数
- `positive`: 正权重记录条数
- `active_groups`: 活跃分组数 `K`（至少 `2`）
- `n_eff`: 总体 Kish 有效样本量 `W^2 / sum(w_i^2)`，其中 `W = sum(w_i)`（对权重整体正倍率缩放严格不变）
- `grand_mean`: 全局带权均值 `mu = sum(w_i * y_i) / W`
- `var_total`: 带权总体方差 `V_T = sum (w_i / W) * (y_i - mu)^2`
- `var_between`: 带权组间方差 `V_B = sum_g (W_g / W) * (mu_g - mu)^2`
- `var_within`: 带权组内方差 `V_W = sum_g (W_g / W) * v_g`，其中 `v_g = sum_{i in g} (w_i / W_g) * (y_i - mu_g)^2`。三者严格满足 `V_T = V_B + V_W`。
- `eta_sq`: 效应量 `V_B / V_T`；当 `V_T == 0` 时返回 `0.0`。
- `f_classic` 与 `omega_sq`: 基于 Kish 有效样本量 `n_eff` 与活跃组数 `K` 的经典带权 F 统计量与校正效应量：
  - 当 `n_eff <= K + 1e-12` 时，二者均返回 `null`；
  - 否则令 `MS_B = n_eff * V_B / (K - 1)`、`MS_W = n_eff * V_W / (n_eff - K)`：
    - 若 `V_T == 0`，返回 `f_classic = 0.0`、`omega_sq = 0.0`；
    - 若 `V_W == 0` 且 `V_B > 0`，返回 `f_classic = null`、`omega_sq = 1.0`；
    - 常规情形返回 `f_classic = MS_B / MS_W`、`omega_sq = (n_eff * V_B - (K - 1) * MS_W) / (n_eff * V_T + MS_W)`。
- `welch_f` 与 `welch_df2`: 异方差稳健 Welch F 检验统计量与 Satterthwaite 有效分母自由度：
  - 对每个活跃组 `g`，令组内 Kish 有效样本量 `n_eff_g = W_g^2 / sum_{i in g} w_i^2`，无偏可靠性加权组方差 `s_g^2 = v_g / (1 - 1 / n_eff_g)`；
  - 当且仅当全部 `K` 个活跃组均满足 `n_eff_g > 1 + 1e-12` 且 `s_g^2 > 0` 时计算：
    `a_g = n_eff_g / s_g^2`，`A = sum_g a_g`，`mu_w = (sum_g a_g * mu_g) / A`，
    `Lambda = (3 / (K^2 - 1)) * sum_g ((1 - a_g / A)^2 / (n_eff_g - 1))`，
    `welch_f = (sum_g a_g * (mu_g - mu_w)^2 / (K - 1)) / (1 + (2 * (K - 2) / 3) * Lambda)`，
    `welch_df2 = 1 / Lambda`；
  - 若任一活跃组不满足上述条件（如单正权观测或组内零方差），二者均返回 `null`。
- `max_pairwise_g`: 最大均值活跃组与最小均值活跃组之间的标准化效应差 `(max_g mu_g - min_g mu_g) / sqrt(V_W)`；若 `V_W == 0` 则返回 `null`。

若带量纲输出字段（`grand_mean`、`var_total`、`var_between`、`var_within`）超出 float64 有限范围则报错。全部无量纲统计量在大基线平移、全体非零正负比例缩放、权重整体正倍率缩放、组号重映射及任意行序与分片归约下均须保持严格一致。

## Benchmark

`make bench` 生成固定种子 `56` 的 500,000 条记录（16 个分组），报告审计耗时 `seconds` 与进程峰值 `rss_bytes`。耗时从打开输入前开始，包含读入、校验与全部计算，不含数据生成与结果打印。标准目标：`seconds <= 0.14`，峰值驻留内存 `<= 48 MiB`。`make asan` 运行原生地址与未定义行为诊断。
