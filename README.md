# 带权分箱平滑与拟合诊断

`make all` 构建原生库，`make test` 运行基础样例，`make asan` 运行原生诊断。支持 Darwin 和 Linux，无第三方 Python 依赖。

```sh
python3 -B locregstat.py audit examples/readings.bin --grid-points 9 --bandwidth 1
```

`audit(flat_rows, *, bandwidth=None, grid_points=64, shard_rows=4096)` 接收一维可迭代的 `x, y, weight` 三元组展开序列；`audit_file(path, *, bandwidth=None, grid_points=64, shard_rows=4096)` 接收二进制文件。文件头为 24 字节、小端 `<8sQQ`，依次为魔数 `LREG01\0\0`、正记录数、保留零。后接恰好指定数目的小端二进制双精度 `<ddd` 记录。

每行三值必须有限，权重不得为负，至少有一行正权重。整数 `grid_points` 取 2 至 256，整数 `shard_rows` 为正且不超过平台的有符号尺寸上限，显式带宽必须有限且大于零。非法输入在 Python 接口明确抛出 `ValueError`（文件访问错误可为 `OSError`），命令行输出 `{"ok":false,"error":"…"}` 并退出 1。

## 数学口径

以下所有求和只含正权重行。设其数目为 $m$，$W=\sum_i w_i$，$\bar x=\sum_i w_i x_i/W$，$\bar y=\sum_i w_i y_i/W$。缺省带宽为

$$h=\sqrt{\frac{\sum_iw_i(x_i-\bar x)^2}{W}}\left(\frac{W^2}{\sum_i w_i^2}\right)^{-1/5}.$$

设 $a=\min x_i$、$b=\max x_i$。非退化时有 129 个等距箱心 $c_k=a+(b-a)k/128$，$k=0,\ldots,128$。$B(t)$ 是距 $t$ 最近的箱心编号，正中点归入较大的编号。浮点边界在箱编号单位上允许 $2\times 10^{-12}$ 的正中点容差。箱位置只决定核权重，局部线性的拟合变量仍是观测的实际横坐标。对任意网格点或观测点 $t$，定义

$$K_j(t)=\exp\!\left(-\frac{(c_{B(t)}-c_{B(x_j)})^2}{2h^2}\right),\qquad
p_j(t)=\frac{w_jK_j(t)}{\sum_k w_kK_k(t)}.$$

$\mu(t)=\sum_j p_j(t)x_j$，$v(t)=\sum_j p_j(t)(x_j-\mu(t))^2$。局部常数（Nadaraya–Watson）与局部线性拟合分别为 $\hat y_M(t)=\sum_j H_{M,j}(t)y_j$，其中

$$H_{NW,j}(t)=p_j(t),\qquad
H_{LL,j}(t)=p_j(t)\left(1+\frac{(t-\mu(t))(x_j-\mu(t))}{v(t)}\right).$$

当有效邻域只有一个横坐标（$v=0$，包括核权重的浮点极限）时，该点的局部线性值为 `null`。网格包括 $a$、$b$ 两端和等距中间点，每项为 `[x, nw, ll]`。同一生成位置的局部模板不随切片方式改变。

对每种拟合，令 $H_{ij}=H_j(x_i)$、$S_M=\sum_i w_i(y_i-\hat y_M(x_i))^2$、$T=\sum_i w_i(y_i-\bar y)^2$。等效拟合自由度 $d_M$ 和等效残差自由度 $\nu_M$ 满足

$$d_M=\sum_i H_{ii},\qquad
\nu_M=m-2d_M+\sum_{ij}\frac{w_i}{w_j}H_{ij}^2.$$

`edf_nw`、`edf_ll` 对应 $d$，`rdf_nw`、`rdf_ll` 对应 $\nu$。`residual_nw` 和 `residual_ll` 为 $\sqrt{S_M/T}$，`r2_nw` 和 `r2_ll` 为 $1-S_M/T$。`adjusted_nw` 和 `adjusted_ll` 为 $1-(m-1)S_M/(\nu_M T)$。该口径在独立误差方差与 $1/w_i$ 成比例时，用 $\nu_M$ 校正残差均方，并用 $m-1$ 校正基线均方；校正比值允许为负。理论上为零的自由度可在 $64m$ 倍双精度机器精度以内归零。

留一时固定原样本的箱定义和带宽，只删除被预测的正权重行自身，同行坐标的其他观测照常计入。令

$$\hat y_{-i}(x_i)=\frac{\sum_{j\ne i} w_jK_j(x_i)y_j}{\sum_{j\ne i} w_jK_j(x_i)},\qquad
P=\sum_i w_i(y_i-\hat y_{-i}(x_i))^2.$$

`loo_residual` 为 $\sqrt{P/T}$，`loo_r2` 为 $1-P/T$。极窄带宽下仍以尚存观测的相对核权重为准。有效预测缺失时两项均为空。

## 退化与协变

输出对象含 `ok=true`、包括零权重行的 `n`、`positive=m`、`bandwidth`、`grid`、以及上述十二个诊断值。常量横坐标时网格只报告带权均值，自动带宽、局部线性及全部诊断为 `null`。显式带宽保留。常量纵坐标时可定义的曲线给出该常量，自由度仍可报告，含 $T$ 的诊断均为 `null`。只要有正权重观测的局部线性拟合无法定义，其整组诊断为空。$\nu_M=0$ 时仅校正优度为空。不可表示的量纲结果返回 `null`。

平移横坐标只平移网格，平移纵坐标只平移拟合值。横坐标乘正数时带宽和网格乘相同因子；显式带宽也应换用相同单位。纵坐标乘非零实数时拟合值乘相同因子，归一化残差、自由度及优度不变。权重同乘正数、调换行序、改变分片方式、加入零权重离群行均不改变统计值。等式以可表示的输入及输出精度为限；输入舍入已抹去的差异无法从报表恢复。

## 规模

标准文件含 500,000 行，使用默认 64 个网格点。打开文件至完整报告的耗时不超过 0.16 秒，目标进程峰值驻留内存不超过 48 MiB。数据生成与构建在统计区间外；原生诊断须无告警。
