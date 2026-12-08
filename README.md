# stataudit — 大规模加权观测流统计汇总

Python 3.9+ 标准库 CLI 加 C11 共享库 `libstatcore.dylib`，无第三方依赖。

## 构建与命令

```bash
make          # 构建共享库
make test     # 自带单元测试
make bench    # 50 万行基准
make asan     # ASan/UBSan 诊断构建并自检
python3 -B stataudit.py gen <out.bin> --rows N [--seed S] [--offset X] [--scale C] [--weight-scale C]
python3 -B stataudit.py audit <spec.json>
python3 -B stataudit.py bench [--rows N] [--shards S]
```

## 数据格式

`.bin` 流为 16 字节头（8 字节魔数 `SCSTREAM` 加小端 int64 行数），其后每行两个小端 float64：观测值与权重（权重为正）。

## audit 接口

spec 为 `{"name": str, "tasks": [task]}`，task 取三种：

- `{"op": "summary", "path": str, "shards": int}`，`shards` 为并行归约分片数，默认 1。
- `{"op": "dist", "logits": [[float]], "labels": [int]}`，`logits` 必须为矩形。
- `{"op": "drift", "path": str, "baseline": str}`。

stdout 输出单个 JSON 对象 `{"name": str, "ok": bool, "tasks": [...]}`，成功项字段：

- summary：`count`、`weight_sum`、`mean`、`variance`、`neff`、`shards`。
- dist：`rows`、`classes`、`log_likelihood`、`cross_entropy`、`kl_uniform`。
- drift：`statistic`、`robust_scale`、`mean_a`、`mean_b`、`var_a`、`var_b`。

失败项只输出 `{"op": str, "ok": false, "error_code": str}`，错误码为 `BAD_STREAM`、`BAD_LABEL`、`NOT_FINITE`。退出码：全部成功 0，存在失败项 1，用法或 spec 结构错误 2（stderr 以 `BAD_SPEC:` 开头），共享库缺失 3。

## 量化目标

- `shards` 取任意值、观测值整体平移、权重整体缩放时，`mean`、`variance`、`statistic` 的读数必须保持一致。
- 极端量级 logits 下 `dist` 三项指标必须有限且准确。
- 50 万行 `summary`：单进程耗时不超过 0.8 秒，峰值 RSS 不超过 64 MB，相对现状加速比不低于 15 倍。
- `make asan` 零内存错误、零未定义行为报告。
