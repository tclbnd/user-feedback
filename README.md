# geomstat

对严格正值的带权样本计算算术、几何、调和均值和对数离差。需要 Python 3.9+、C11 编译器、make 和 POSIX 系统。

```sh
make test
python3 -B geomstat.py audit examples/sample.bin
python3 -B geomstat.py gen readings.bin --rows 500000 --layout 0
python3 -B geomstat.py bench readings.bin --shard-rows 4096
make asan
```

## 输入与接口

GEOM01 是小端二进制格式。24 字节文件头 `<8sQQ` 由魔数 `GEOM01\0\0`（末两字节均为 NUL）、无符号 64 位总行数及布局号组成。每行 16 字节，布局 0 为 `<dd`（`x, w`），布局 1 为 `<dQ`（`x, count`）。计数范围为 `0..2**53`，含两端。文件长度须恰好为 `24 + 16 * n` 字节。文件在调用期间须保持稳定。

- `audit(flat_rows, *, shard_rows=4096)` 接收平铺的 `[x0, w0, x1, w1, ...]`，支持序列、`array('d')` 和单遍迭代器。
- `audit_file(path, *, shard_rows=4096)` 接收文件路径。两接口都要求 `shard_rows` 为正整数，分片大小不影响统计结果。
- 所有 `x` 必须是有限正数，包括零权重行的 `x`。权重必须有限且非负，并且至少有一行的权重严格为正。行字段、分片大小均拒绝布尔值和字符串。
- 成功结果含 `ok: true`、总行数 `n`、正权行数 `positive` 和下列五项统计。非法数据或超范围结果抛出 `ValueError`，文件 I/O 错误抛出 `OSError`。CLI 的统计或 I/O 失败输出 `{"ok": false, "error": "..."}` 并退出 1。

## 统计口径

所有统计只使用正权行。记 `W = Σw`、`L = Σ(w * ln(x)) / W`、`V = Σ(w * (ln(x) - L)^2) / W`。

| 字段 | 值 |
| --- | --- |
| `arith_mean` | `Σ(w * x) / W` |
| `geom_mean` | `exp(L)` |
| `harm_mean` | `W / Σ(w / x)` |
| `log_sd` | `sqrt(V)` |
| `gcv` | `sqrt(expm1(V))` |

正权读数全部相同则三项均值等于该值，两项离差均为零。当 `expm1(V)` 超过有限 binary64 范围时，原生接口返回 `ACC_RANGE`，Python 抛出 `ValueError`。有限且极小的输出按双精度舍入。

## 校验与性能

当变换后的输入仍是合法可表示的数值时，同乘正尺度后三项均值按比例变化，`log_sd` 和 `gcv` 不变。取倒数后算术、调和均值互为原值的倒数，几何均值取原值的倒数，两项离差保持不变。统一改变所有权重单位、拆分合并同值记录、调换记录顺序、改变分片大小、在等价布局间切换或加入合法零权行，均不改变统计口径。微小相对波动以实际存储的 binary64 输入为准。

文件统计入口需要在 C 端零拷贝访问记录。五十万行文件的单次统计调用和 CLI 端到端耗时均须不超过 0.14 秒，进程峰值 RSS 须不超过 48 MiB。CLI 耗时取三次独立运行的中位数，涵盖 Python 启动到 JSON 输出，生成数据和构建另计。原生例程须通过 `make asan` 的地址和未定义行为检查。
