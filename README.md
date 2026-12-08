# calstat

二分类带权评估命令行，使用 Python 3 与 C11。运行 `make` 生成 `libcalcore.dylib`，运行 `make test` 执行基础单元测试，运行 `make asan` 执行原生诊断。运行 `make clean` 清理产物。

## 输入记录

输入文件没有头部。每条记录按小端顺序存放 `double logit, int32 label, double weight`，共 20 字节，无填充。打分、权重须为有限值，标签限 0 或 1，权重非负。零权重行计入输入行数，所有指标仅使用有正权重的记录。零字节文件或没有正权重的文件无法评估。

## 命令

```text
python3 -B calstat.py eval <input.bin> [--bins 16] [--shards 1] [--eps 0]
python3 -B calstat.py gen <out.bin> [--rows 400000] [--seed 2026]
python3 -B calstat.py bench [--rows 400000]
```

`eval` 输出一行 JSON。分桶数和请求片数均为正整数。分片按有效样本的原始顺序切分，片数可超过行数。目标支持至少 256 个分桶。对数损失基于真实类别的预测概率，允许用 `eps` 指定该概率的截断下界，取值范围为 0 至 0.5，0 表示不截断。生成命令输出路径与行数，压测命令生成临时数据并用 32 桶和 64 片完整评估，报告子进程的 `seconds` 和峰值 `max_rss`（字节）。

## JSON 输出

- `ok`、`rows`、`bins`、`shards` 分别为成功状态、输入行数、请求桶数和请求片数。
- `brier` 是带权 Brier 分数，`log_loss` 是带权二分类对数损失。
- `ece_width`、`ece_frequency` 是等宽和等频的带权校准误差。等宽桶沿概率从 0 到 1 划分，左闭右开，最后一桶包含 1。等频桶沿从低分到高分的累计样本频率划分，各桶在频率轴上等长。同分记录使用该组开始前的累计频率判定桶位。空桶不贡献误差。
- `roc_auc` 和 `pr_auc` 分别是受试者工作特征曲线和精确率召回率曲线的面积。每个不同打分对应一个阈值，同分记录共同进入曲线，曲线点之间直线相连。精确率召回率曲线起点的召回率为 0、精确率为 1。缺少任一类别的正权重时，`roc_auc` 为 null。缺少正类的正权重时，`pr_auc` 为 null。
- 失败返回 `ok=false` 和 `error`，退出状态为 1。错误包括 `ERR_BIN_CAP`、`ERR_IO`、`ERR_FORMAT`、`ERR_WEIGHT` 和 `ERR_MEMORY`。非法命令参数由命令行解析器处理。
