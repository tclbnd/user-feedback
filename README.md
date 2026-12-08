# quantstat

大规模一维带权稳健位置与尺度统计工具（Python + C11 扩展）。

## 命令入口

```bash
make all
make test
make asan
python3 -B quantstat.py bench
```

## API 规范

模块 `quantstat.py` 提供：

```python
summarize(xs, ws, qs=(0.1, 0.25, 0.5, 0.75, 0.9), alpha=0.1, huber_k=1.345) -> dict
```

- **输入参数**：
  - `xs`, `ws`：等长一维数值序列（支持 `array('d')`、`memoryview`、`list`），至少 1 个元素；
  - 若 `xs`/`ws` 长度不等、为空、包含 `NaN` 或 `±Inf`、存在负权重 `w < 0`、正权重总和为 `0`、任一 `q` 不在 `[0, 1]`、`alpha` 不在 `[0, 0.5)` 或 `huber_k <= 0`，均须抛出 `ValueError`；
  - 权重为 `0` 的样本对全部统计量均无任何影响（即便其 `x` 值极大）。
- **返回字典**：
  - `quantiles`：与 `qs` 等长的 `list[float]`，采用带权经验分布对称中点分位口径（剔除零权样本、按 `x` 升序合并同值权重后，对 $q \in (0,1)$ 取下分位 $F(x)\ge q$ 与上分位 $F(x)>q$ 的算术均值，$q=0$ 取最小有效值、$q=1$ 取最大有效值，严格满足置换不变与镜像对称 $Q_q(-x) = -Q_{1-q}(x)$）；
  - `median`：带权中位数（即 `q = 0.5` 分位数）；
  - `mad`：规范化带权绝对中位差 `1.4826 * weighted_median(|x_i - median|, w)`；
  - `trimmed_mean`：双侧 `alpha` 带权截尾均值——按 `x` 升序仅保留累计权重区间 $[\alpha W, (1 - \alpha) W]$ 内的精确质量（边界样本按落入区间的精确部分权重计入），再求加权平均；
  - `huber_loc`：带权 Huber M-位置估计（以 `median` 为初值、`mad` 为固定尺度参数 `s`、阈值 `k = huber_k`，迭代求加权稳健位置直至收敛 `|delta| <= 1e-12 * max(1, s)`；当 `mad == 0` 时直接返回 `median`）；
  - `n_effective`：正权重样本条数（`int`）。

## 性能与内存目标

`python3 -B quantstat.py bench` 对 `500,000` 条带权样本执行完整 `summarize`：
- 墙钟总耗时 `<= 0.18s`；
- 峰值驻留内存 `<= 48 MiB`；
- `make asan` 零报错。

## 实现说明

- `src/qkernel.c`：C11 原生内核。对 `(x, w)` 配对做内省排序（introsort，
  退化输入下回退堆排序，保证 O(n log n)），同值就地合并；分位数采用
  “下分位 `F(x) >= q` 与上分位 `F(x) > q` 取中点”的对称口径。
- 权重先按最大正权归一化，再以 `long double` 累加总质量与累积分布，
  因此对任意有限的整体正系数缩放免疫，且长序列无累积漂移；零权样本在
  进入任何统计量前即被剔除。
- 截尾均值按累计权重区间 `[alpha W, (1-alpha)W]` 保留边界样本的精确
  部分质量；当半数以上取值相同导致 `mad == 0` 时，Huber 迭代直接返回
  中位数，杜绝除零。
- 所有非法输入（空/不等长、NaN/Inf、负权或全零权、越界 `q`/`alpha`、
  非正 `huber_k`）均以错误码返回，由 `quantstat.py` 转译为 `ValueError`。
- `quantstat.py`：仅负责缓冲适配与错误转译，通过 ctypes 以零拷贝指针
  把 `array('d')` / 可写或只读 `memoryview` 直接传给内核，普通可迭代
  对象只物化一次。
- 内核原生工作内存约 `19.1 MiB`（50 万样本：两个 16 字节配对数组 +
  一个 8 字节累积分布数组）。
