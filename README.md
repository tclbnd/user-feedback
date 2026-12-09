# 带权稳健位置与尺度核算

需要 Python 3.9+、支持 C11 的编译器、POSIX 和 make。可用命令为
`make test`、`make asan`、`make bench`、`make clean`、
`python3 -B mstat.py gen PATH --rows N --seed 120` 和
`python3 -B mstat.py audit PATH --huber-k 1.345 --shard-rows 4096`。

## 输入

文件头固定 24 字节，小端 `<8sQQ`，依次是八字节魔数 `MSTA01\0\0`、正记录数
`n` 及值为零的保留字段。恰有 `n` 条小端 `<dd` 记录，每条为 `(value, weight)`。
截断、尾随字节、非法魔数和非零保留字段属于非法文件。
Python 接口为 `audit(flat_rows, *, huber_k=1.345, shard_rows=4096)` 和
`audit_file(path, *, huber_k=1.345, shard_rows=4096)`。内存输入是非空的平铺
数值序列，支持 `array('d')`。分片长度为任意正整数。调节参数 `huber_k` 必须有限且大于零，
两个参数均不接受布尔值。观测及权重均须有限，拒绝负权重及全零权重。合法零权行只计入 `n`。
非法输入抛出 `ValueError`，文件系统错误可抛出 `OSError`。命令失败时退出 1，并输出
`{"ok":false,"error":"原因"}`。

## 结果定义

成功输出 `ok:true`、总行数 `n`、正权记录行数 `positive` 和以下统计量。
在所有数学定义中只考虑正权重行，记总权重为 $W$，概率权重为 $p_i=w_i/W$。

**带权中位数与尺度。** 对任意带权数值 $v_i$，中位数为使
$\sum_{v_i<v}p_i\le 1/2$ 且 $\sum_{v_i>v}p_i\le 1/2$ 的闭区间中点。当权重恰好在两个
相邻不同值之间分半时，它是两值的算术中点。记 $m=\operatorname{med}_p(x)$ 及
$d=\operatorname{med}_p(|x-m|)$，分别输出为 `median` 和 `mad`，MAD 不乘正态校准常数。

**Huber 联合估计。** 在 $d>0$ 时写 $k=\texttt{huber\_k}$，$z_i=(x_i-\mu)/\sigma$，
$\psi_k(z)=\max(-k,\min(k,z))$。本项目的尺度校准常数为
$b(k)=k^2[1/8+1/(8(1+k))]$，位置 $\mu$、正尺度 $\sigma$ 满足

$$\sum_i p_i\psi_k(z_i)=0,\qquad \sum_i p_i\psi_k(z_i)^2=b(k).$$

等价的加权重估计不动点为
$\mu=\sum_i p_i a_i x_i/\sum_i p_i a_i$ 及
$\sigma^2=\sum_i p_i a_i^2(x_i-\mu)^2/b(k)$，其中
$a_i=\min(1,k/|z_i|)$，$z_i=0$ 时 $a_i=1$。
输出 `huber_location` 和 `huber_scale`。边界之外的权重质量
$\sum_{|z_i|>k}p_i$ 为 `outlier_weight_fraction`，边界本身不计入。
令 $\bar x=\sum_i p_ix_i$，普通总体标准差
$s_0=\sqrt{\sum_i p_i(x_i-\bar x)^2}$。`standard_deviation_ratio` 为 $\sigma/s_0$。

**Tukey 双权。** 设 $u_i=(x_i-\theta)/(4.685d)$，$b_i=(1-u_i^2)^2$ 当 $|u_i|<1$，其余
为零。约定的局部位置解以 $m$ 为初值，由不动点映射
$T(\theta)=\sum_i p_i b_ix_i/\sum_i p_ib_i$ 定义；
取该轨迹上首次 $|T(\theta)-\theta|\le 2\cdot10^{-13}d$ 的 $\theta$，未达到时取
第 256 次映射的值。输出 `tukey_location` 及在该位置处的双权均方根尺度
`tukey_scale`，后者为 $\sqrt{\sum_i p_ib_i(x_i-\theta)^2/\sum_i p_ib_i}$。

**退化。** MAD 为零时，两个稳健位置均为 $m$，两个稳健尺度均为零，
`standard_deviation_ratio` 为 `null`，离群权重占比是不同于 $m$ 的正权重质量。
全常量样本的离群占比为零。任一有限数学结果超出有限 binary64 的最大范围时拒绝该输入，
低于可表示范围的结果按 binary64 舍入。

## 不变量

平移观测时，带量纲的位置随之平移，尺度与两个无量纲指标不变。对任意非零缩放 $s$，
位置乘 $s$，尺度乘 $|s|$，无量纲指标不变。整体乘正权重因子、调换顺序、分片边界、
加合法零权离群点、拆并同值权重不改变统计量。总行数与正权行数始终反映实际输入。
覆盖极大基线平移、极大极小正负尺度以及极端权重倍率。比较基于实际输入的 binary64 数值，
允许浮点舍入误差。权重距一半不超过总重的约四倍机器精度时视作平分；
离群边界离舍入误差阈值以内按相等处理。

## 资源目标

`python3 -B mstat.py bench [PATH]` 输出统计结果及 `seconds`、`rss_bytes`。
默认样本为固定种子的一组五十万行合成观测，包含量化并列、非均匀权重与稀疏离群点。
传入路径可单独审计标准输入。计时从打开文件前开始，覆盖加载、校验与完整统计，排除样本生成和
结果打印。标准上限为 0.16 秒及 48 MiB 的进程驻留内存峰值。`make asan` 应无地址和未定义行为告警。
