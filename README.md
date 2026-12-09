# rankshift

对比两组带权一维读数。需要 Python 3.9+、支持 C11 的 Clang 或 GCC、POSIX 系统及 make。

```sh
make test
python3 -B rankshift.py compare examples/paired.bin
python3 -B rankshift.py gen readings.bin --rows 500000
python3 -B rankshift.py bench readings.bin
make asan
```

## 输入

二进制文件全部采用小端格式。24 字节文件头为 `<8sQQ`，依次是魔数 `RANK01\0\0`、行数 `n`、记录布局编号。布局 0 的行是 `<ddq`，布局 1 的行是 `<ddd`。两种布局每行均为 24 字节，字段依次是读数、权重、样本编号。文件大小须恰为 `24 + 24n`。

`compare(flat_rows, *, shard_rows=4096)` 接受按三元组平铺的一维数值序列或迭代器，`compare_file(path, *, shard_rows=4096)` 接受上述文件。分片大小为任意正整数。读数和权重必须是有限数，权重非负，样本编号必须等于 0 或 1。接口中的布尔值和数字文本不视为数值。零权重的字段也须合法，每组都须有正权重。无效输入抛出 `ValueError`，文件系统错误抛出 `OSError`。命令行失败输出含 `ok: false` 和 `error` 的对象并退出 1。

## 统计口径

对样本 `j`，令 `Tⱼ = Σwᵢ > 0`，其右连续经验分布为 `Fⱼ(t) = Σ[wᵢ : xᵢ ≤ t] / Tⱼ`，`Fⱼ(t⁻)` 为左极限，`ΔFⱼ(t) = Fⱼ(t) − Fⱼ(t⁻)`。记 `X ~ F₀`、`Y ~ F₁` 相互独立，并令 `Gⱼ(t) = Fⱼ(t⁻) + ΔFⱼ(t) / 2`。

- `auc` 是 `P(X > Y) + P(X = Y) / 2 = ∫ G₁ dF₀`。
- `cliff_delta` 是 `2 · auc − 1`。
- `median_diff` 是 `m₀ − m₁`，其中 `mⱼ = (inf{x : Fⱼ(x) ≥ 1/2} + inf{x : Fⱼ(x) > 1/2}) / 2`。
- `rank_dev` 是 `(auc − 1/2) / (s₀² + s₁²)^(1/2)`，其中 `s₀² = Var[G₁(X)]`、`s₁² = Var[G₀(Y)]`。两组各自的秩偏离都退化为常数时 `s₀² + s₁² = 0`，此项为 `null`。

换序、分片、把同一读数的权重原子任意拆分或合并、加入合法零权记录，以及各样本权重独立乘任意正倍率，都不影响四项统计量。两样本互换时 `auc` 变为 `1 − auc`，`cliff_delta`、`median_diff` 与 `rank_dev` 取反。全体读数平移时 `auc`、`cliff_delta` 与 `rank_dev` 不变，`median_diff` 不变；乘有限非零尺度 `s` 时 `median_diff` 乘 `s`，若 `s < 0` 则另三项按两样本互换的规则镜像。约定在读数经过输入浮点舍入后仍能表示相应变化的范围内比较这些不变量。输出采用二进制双精度，超出有限范围的位移明确拒绝。

成功结果另含 `ok: true`、总行数 `n` 与两个样本各自的正权行数 `positive`。两样本互换时两个计数相应交换。

## 规模约定

标准输入固定五十万行，由上面的 `gen` 命令生成。打开数据到完整结果返回的时间上限为 0.14 秒，进程峰值驻留内存不超过 48 MiB。`bench` 另输出 `seconds` 和 `rss_bytes`。原生地址和未定义行为诊断要求零告警。
