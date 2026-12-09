# ineqstat

带权分层不平等指数与可加熵分解审计工具。支持最多 4096 个分组编号（`0` 至 `4095`）。构建与运行只需要 Python 3、支持 C11 的 Clang 或 GCC、POSIX 文件接口及 make。以下命令均在项目根目录运行。

```sh
make test
python3 -B ineqstat.py gen billing.bin --rows 120 --groups 6 --seed 55
python3 -B ineqstat.py audit billing.bin --epsilon 0.5
make bench
make asan
make clean
```

## Input

二进制文件使用小端序。24 字节文件头为 `<8sQQ`，依次为 `INQST01\0`、记录数 `n`、保留字段（固定为 `0`）。其后严格包含 `n` 条记录，每条 24 字节，按 `<ddd` 存放 `(group_id, value, weight)` 三个 float64，其中 `group_id` 必须是 `[0, 4095]` 内的精确整数值。文件头 `n == 0`、魔数错误、保留字段非零、数据截断或有尾随多余字节时拒绝。

Python 接口：
- `audit(flat_rows, *, epsilon=0.5, shard_rows=4096)`：接受按 3 个一组的平铺数值序列或原生 `array('d')`（无需文件头），长度须为 3 的正整数倍。
- `audit_file(path, *, epsilon=0.5, shard_rows=4096)`：读取上述二进制文件。

输入合法性规则：
- `group_id` 须为 `[0, 4095]` 内的有限整数；
- `value` 须为有限非负数（`value >= 0`）；
- `weight` 须为有限非负数（`weight >= 0`）；
- `epsilon` 须为有限正数且不等于 `1.0`（范围 `(0, 10]`，且 `|epsilon - 1.0| >= 1e-6`）；
- `shard_rows` 须为正整数；
- 权重为 `0` 的记录被彻底忽略，不计入 `positive`、不计入 `active_groups`，不影响任何统计结果（但其自身字段仍须满足上述合法性检查）；
- 至少存在一条 `weight > 0` 的记录，且所有正权记录的加权总值 `sum(w_i * y_i) > 0`，否则视为非法输入并拒绝。

非法输入或读取失败时，CLI 退出码为 `1` 并输出带 `error` 字段的 JSON；Python API 抛出 `ValueError` 或 `OSError`。

## Output

成功时输出 JSON 对象（Python API 返回对应字典）：

- `ok`: `true`
- `n`: 总记录条数
- `positive`: 正权重记录条数
- `active_groups`: 至少包含一条正权重记录的分组数量
- `mean`: 正权重记录的带权均值 `mu = sum(w_i * y_i) / W`，其中 `W = sum(w_i)`
- `gini`: 带权基尼系数，定义为
  `G = sum_{i,j} w_i * w_j * |y_i - y_j| / (2 * W^2 * mu)`。
  将正权记录按 `y` 升序排列后等价于 `sum_k w_k * y_k * (2 * C_{<k} + w_k - W) / (W^2 * mu)`，其中 `C_{<k}` 为排在第 `k` 条之前的累计权重。该定义对并列值次序、样本置换、全量正比例缩放、权重整体正倍率缩放及人口复制均严格不变。
- `theil_t`, `theil_t_between`, `theil_t_within`: 泰尔 T 指数（GE(1)）及其精确组间、组内分解：
  - `T = sum_{w_i>0, y_i>0} (w_i * y_i / (W * mu)) * ln(y_i / mu)`（`y_i == 0` 项按极限 `0 * ln 0 = 0` 处理）；
  - 对每个正权和 `W_g > 0` 的组，组均值 `mu_g = sum_{i in g} w_i * y_i / W_g`、组收入占比 `s_g = (W_g * mu_g) / (W * mu)`；
  - `T_B = sum_{mu_g > 0} s_g * ln(mu_g / mu)`，`T_W = sum_{mu_g > 0} s_g * T_g`，严格满足 `T = T_B + T_W`。
- `theil_l`, `theil_l_between`, `theil_l_within`: 泰尔 L 指数（MLD，GE(0)）及其组间、组内分解：
  - 当所有正权记录均满足 `y_i > 0` 时：`L = sum (w_i / W) * ln(mu / y_i)`，`L_B = sum (W_g / W) * ln(mu / mu_g)`，`L_W = sum (W_g / W) * L_g`，严格满足 `L = L_B + L_W`；
  - 若存在任意正权记录满足 `y_i == 0`，三项均返回 `null`。
- `atkinson`: 给定不平等厌恶参数 `epsilon` 的阿特金森指数：
  - `A_eps = 1 - (sum_{w_i>0} (w_i / W) * (y_i / mu)^(1 - epsilon))^(1 / (1 - epsilon))`；
  - 当 `epsilon > 1` 且存在任意正权记录满足 `y_i == 0` 时，按极限定义为 `1.0`。
- `lorenz_deciles`: 长度为 `10` 的列表，依次为累计权重比例 `p = 0.1, 0.2, ..., 1.0` 处的洛伦兹曲线值 `L(p)`。将正权记录按 `y` 升序排列，每条记录占据连续权重区间 `[C_{<k}/W, (C_{<k}+w_k)/W]` 并以恒定密度 `y_k / mu` 贡献累计份额，在目标分位点 `p` 处按该区间线性插值计算，`L(1.0) = 1.0`。

全部无量纲不平等指标在正值全量缩放（包括极大与极小数量级）、权重全量正倍率缩放（包括极大与极小数量级）、人口复制、分组编号重映射与任意行序置换下均须保持严格一致。

## Benchmark

`make bench` 生成固定种子 `55` 的 500,000 条记录（16 个分组），报告审计耗时 `seconds` 与进程峰值 `rss_bytes`。耗时从打开输入前开始，包含读入、校验与全部统计计算，不含数据生成与结果打印。标准目标：`seconds <= 0.16`，峰值驻留内存 `<= 48 MiB`。`make asan` 运行原生地址与未定义行为诊断。
