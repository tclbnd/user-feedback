# 带权能量统计

需要 Python 3、支持 C11 的编译器、POSIX 与 make。

```sh
make test
python3 -B energystat.py gen samples.bin --mode paired --rows 200
python3 -B energystat.py audit samples.bin --shard-rows 31
make bench
make asan
make clean
```

## 输入

小端二进制头为 24 字节 `<8sQQ`，依次为八字节魔数 `ENERG01\0`、正记录数和模式（零为分组，一为配对）。记录都是 24 字节 `<ddd`。分组记录依次是 `value, weight, group_flag`，组标记仅为 0 或 1。配对记录是 `x, y, weight`。文件必须严格匹配声明的长度。

Python 接口 `audit_file(path, *, shard_rows=4096)` 和 `audit(flat_rows, *, mode="grouped", shard_rows=4096)`，后者接收平铺数值序列或 `array('d')`。分片大小为正整数，从一条到整个文件均合法，分片不改变总体。所有字段均须有限，权重非负。零权重记录仍校验字段，随后不参与统计。配对至少一条正权记录，分组两个组各至少一条正权记录。非法输入时接口抛出 `ValueError` 或 `OSError`，命令返回状态一和 `{"ok":false,"error":"原因"}`。

## 输出

成功返回 `ok:true`、`mode`（`grouped` 或 `paired`）、总记录数 `n`、正权记录数 `positive`，以及模式对应字段。

### 两组分布

各组权重分别归一为一，得到经验概率分布 $P,Q$。设 $X,X'\sim P$、$Y,Y'\sim Q$ 独立抽样，$H=(P+Q)/2$，$Z,Z'\sim H$ 也相互独立。

- `energy` 是线性量纲的能量差异 $2E|X-Y|-E|X-X'|-E|Y-Y'|$，采用文献中能量距离的平方形式，不再开根。
- `normalized_energy` 是 `energy` 除以 $E|Z-Z'|$。分母为零时返回 `null`。
- `cvm` 是带权双样本 Cramér–von Mises 差异。在合并支持集的每个值 $v$ 处，以两组归一化概率的均值 $H\{v\}$ 加权平方差：$\sum_v H\{v\}[F_{P,mid}(v)-F_{Q,mid}(v)]^2$，$F_{D,mid}(v)=D(-\infty,v)+D\{v\}/2$。合并支持集只有一个值时返回 `null`，此时绝对能量差异为零。两个不同的单值分布之间仍有定义。

### 成对读数

以全部正权重之和归一，得到 $p_i$。令 $a_{ij}=|x_i-x_j|$，$b_{ij}=|y_i-y_j|$。以 $a_{i\cdot}=\sum_jp_j a_{ij}$、$a_{\cdot\cdot}=\sum_i p_i a_{i\cdot}$ 定义双中心化距离 $A_{ij}=a_{ij}-a_{i\cdot}-a_{j\cdot}+a_{\cdot\cdot}$，$B$ 同理。定义 $V_{xy}=\sum_{ij}p_ip_jA_{ij}B_{ij}$，$V_{xx},V_{yy}$ 分别用 $A_{ij}^2,B_{ij}^2$ 替换乘积。

- `distance_correlation` 为 $\sqrt{V_{xy}/\sqrt{V_{xx}V_{yy}}}$，即带权距离相关系数的有偏总体形式。
- `brownian_covariance_normalized` 为 $V_{xy}/\sqrt{V_{xx}V_{yy}}$，即标准化的平方距离协方差。
- 任意一侧只有一个有效值，或只有一条有效记录时，两者均返回 `null`。存在定义但精确协方差为零时，两者均为零。

## 不变量与资源目标

分组中对两组读数共同平移或作非零尺度变换时，两项无量纲统计值（包括反射后的并列原子）不变，绝对能量差异乘尺度绝对值。配对中两轴可独立平移和作非零尺度变换，交换轴也不改变统计值。统一缩放权重、调换记录顺序、改变分片边界、拆分或合并同值原子的权重不改变统计值。输入以 float64 表示，变换后的输入若已经舍入，比较基于实际输入；绝对量超出有限 float64 时拒绝。数值结果允许通常的浮点舍入误差。

`bench` 用固定种子的五十万条配对观测，包含非线性依赖、量化读数及非均匀权重。`--mode grouped` 可运行同等大小的分组基准。`seconds` 计入打开文件、检验、分片读取和完整统计，排除数据生成和结果打印；`rss_bytes` 为进程峰值。标准上限 0.16 秒及 48 MiB。要求精确统计、时间复杂度不超过 $O(n\log n)$、空间 $O(n)$。`make asan` 运行原生地址及未定义行为诊断。

能量差异与距离协方差的术语见 [Energy statistics](https://www.sciencedirect.com/science/article/abs/pii/S0378375813000633) 与 [Brownian distance covariance](https://arxiv.org/abs/1010.0297)。
