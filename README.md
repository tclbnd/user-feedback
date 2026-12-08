# robreg

带权回归审计工具，使用 Python 3 命令行和 C11 计算核心，无第三方依赖。

## 构建与命令

- `make` 构建 `librobcore.dylib`。
- `make test` 运行基础单元测试。
- `make asan` 构建并运行原生诊断程序 `robcore_asan`，启用 AddressSanitizer 和 UndefinedBehaviorSanitizer。
- `make bench` 运行标准规模压测。
- `make clean` 清理构建产物。

## 二进制矩阵

`RBMAT001` 为八字节魔数，随后依次是小端有符号 64 位整数行数和特征列数。每行依次保存权重、目标值和全部特征，每个字段均为小端 64 位浮点数。行列数为正，记录完整且无尾随字节。行值须有限，权重非负，零权重行不参与拟合，正权重样本须能确定唯一模型。

## CLI

```text
python3 -B robreg.py gen <out.bin> --rows N --cols D --seed S [--offset-x OX] [--offset-y OY] [--scale-x SX] [--scale-y SY] [--weight-scale WS] [--outliers R]
python3 -B robreg.py audit <spec.json>
python3 -B robreg.py bench --rows 250000 --cols 10
```

`gen` 按种子生成确定性的带权数据并输出路径、行数和列数。偏移默认零，特征、目标和权重倍率默认一。`--outliers` 是零至一之间的离群比例，默认零。生成器先构造基准数据，再分别转换特征、目标和权重。零起始特征列的真实基准斜率绝对值从 0.75 起按 0.125 增长，每七列循环，符号逐列交替且第一列为正。离群行的目标扰动绝对值为 300，再应用目标值倍率及偏移。

`audit` 接受单个任务对象，或含有可选 `name` 和 `tasks` 数组的对象。输入相对路径以任务文件所在目录为基准。

- `{"op":"ols","path":"data.bin","shards":16}` 拟合带截距的加权最小二乘。`shards` 是正整数，默认一，超过行数时按行数处理。
- `{"op":"huber","path":"data.bin","delta":0.35,"max_iter":50}` 拟合带截距的加权 Huber 回归，以加权最小二乘起步，按原始权重乘以每轮的 Huber 权重。收敛相对容差为 `1e-10`。`delta` 为正且有限，`max_iter` 为正整数，默认 50。到达上限时返回最后一次模型和收敛状态。

成功任务输出 `ok`、`rows`、`cols`、`intercept`、`coef`、`r2`、`rmse`、`residual_mean`。残差为观测值减预测值，三项指标均以文件中的原始样本权重计算。目标值恒定时，完全拟合的 `r2` 为一，其余为零。Huber 任务还输出 `iterations` 和 `converged`。单任务直接输出结果，批任务输出 `{"name":...,"tasks":[...]}`。输入或拟合失败时对应任务返回 `ok=false` 和 `error`，有失败任务时进程退出码为 1。

`bench` 生成临时数据，执行 1、16、128 片的 OLS 和一次带 5% 离群点的 Huber 核算。输出整体和各任务的 `seconds`，以及进程峰值驻留内存 `max_rss`（字节）。计时从数据生成结束后开始。

## 指标要求

- 整体变更权重单位时，斜率、截距和误差读数保持一致。特征与目标共同平移时，只有截距按坐标原点变化。特征缩放时，斜率按其倒数缩放。
- 分片数变化时模型和指标保持一致，支持 28 列及更宽的特征表。5% 极端离群点下仍应恢复接近真实值的斜率。目标与阈值同比例缩放时，Huber 斜率同倍缩放。
- 标准规模的完整回归核算耗时不超过 0.30 秒，峰值 RSS 不超过 48 MiB。原生诊断无报告。
