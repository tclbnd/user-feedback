# 带权稳健统计核对

需要 Python 3.9 或更新版本、C11 编译器和 Make。Python 依赖仅为标准库。运行 `make all` 构建 C 共享库，`make test` 运行基础用例，`make bench` 执行五十万行标准基准，`make asan` 运行原生地址与未定义行为诊断，`make clean` 清理构建产物。原生诊断应退出零且没有告警。

导入 `tailstat` 后，`audit(flat_rows, *, alpha=0.1, shard_rows=4096)` 接收一维可迭代数列，依次为值、权重、值、权重。`audit_file(path, *, alpha=0.1, shard_rows=4096)` 接收二进制文件。两个入口返回相同字典。文件格式为小端 `<8sQQ` 二十四字节文件头，依次为 `TAIL01\0\0`、行数 `n`、保留字零，后面紧跟恰好 `n` 个 `<dd` 值权重对。拒绝行数与实际大小不符或保留字非零的文件。命令行用法如下。

    python3 -B tailstat.py gen observations.bin --rows 500000
    python3 -B tailstat.py audit observations.bin --alpha 0.1 --shard-rows 4096
    python3 -B tailstat.py bench

## 统计定义

所有输入值与权重都必须有限。负权重、无正权重、空数据、奇数长度和无效文件结构均为非法。要求 `0 < alpha < 0.5` 且 `shard_rows` 是正整数。Python 接口对无效数据或参数抛出 `ValueError`，无法打开文件时抛出 `OSError`。命令行拒绝输入时输出错误 JSON 并返回非零状态。

记正权重样本的不同取值为 \(x_1<\dots<x_k\)。同值权重合为 \(w_j\)，\(W=\sum_jw_j\)，累计比例 \(F_0=0,\ F_j=\sum_{i\le j} w_i/W\)。零权重行对统计量无贡献，但计入总行数。除 `ok`、总行数 `n` 与正权重行数 `positive` 外，结果包含以下字段。

- **稳健分位数。** 在概率点 \(p_j=(F_{j-1}+F_j)/2\) 取 \(Q(p_j)=x_j\)，其间线性插值，两端分别延拓为最小值与最大值。`q_low`、`median`、`q_high` 分别等于 \(Q(\alpha),Q(1/2),Q(1-\alpha)\)。单一取值时 \(Q\) 恒为该值。
- **截尾均值和条件尾均值。** 令 \(G(u)=x_j\) 当 \(F_{j-1}<u\le F_j\)。这三个积分使用阶梯 \(G\)，分位数则遵循上面的中点定义。`trimmed_mean` 为 \(\int_\alpha^{1-\alpha}G(u)\,\mathrm{d}u/(1-2\alpha)\)。`lower_cvar` 为 \(\int_0^\alpha G(u)\,\mathrm{d}u/\alpha\)，`upper_cvar` 为 \(\int_{1-\alpha}^1 G(u)\,\mathrm{d}u/\alpha\)。尾缘落在一档内部时只取概率区间重合的质量。
- **温莎化离散与形状。** \(y_j=\max(Q(\alpha),\min(x_j,Q(1-\alpha)))\)，\(\mu=\sum_jw_jy_j/W\)，\(m_r=\sum_jw_j(y_j-\mu)^r/W\)。`winsor_std` 为总体标准差 \(\sqrt{m_2}\)，`winsor_skew` 为 \(m_3/m_2^{3/2}\)，`winsor_excess` 为 \(m_4/m_2^2-3\)。当 \(m_2=0\) 时标准差为零，两个形状量均为 `null`。两个形状量超出可表示范围时也共同返回 `null`。全常量和单正权样本的所有位置量均为该常量。

## 不变量与基准

共同平移 \(b\) 后，所有位置量加 \(b\)，尺度和形状不变。所有值乘有限非零比例 \(s\) 时，位置量乘 \(s\)，标准差乘 \(|s|\)。若 \(s<0\)，高低分位数互换、上下尾条件均值互换、偏度变号，超额峰度不变。权重同乘正数时结果不变。重新排序、改变 `shard_rows`、同值拆分权重、加入零权重行均不改变统计量。行数只根据输入本身计数。比较以输入和输出的双精度舍入误差为准，包括约十亿的基线、极大或极小的非零尺度与权重单位。

五十万行基准使用固定种子的连续双群分布及非等权观测，命令报告读取文件到输出统计结果的 `seconds` 和峰值驻留内存 `rss_bytes`。预生成的标准文件也用于从外部测量冷启动命令，计入进程启动、读取、分析和输出，样本生成和构建共享库在计时之外。要求耗时不超过 0.14 秒，峰值驻留内存不超过 48 MiB。
