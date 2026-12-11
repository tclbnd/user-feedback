# tensorgrad — 零依赖静态张量计算图反向自动微分、梯度检查点与微批数值对齐引擎

## 概览

`tensorgrad` 是纯 C++17 实现的零外部依赖二维张量（`double`）静态计算图自动微分引擎，支持二维广播算子、完整耦合项层归一化（`LAYERNORM`）、数值稳定交叉熵（`SOFTMAX_CE`）、非整除微批加权梯度累积与分段激活检查点重计算（Gradient Checkpointing）。

## 构建与运行

```bash
make all
./tensorgrad eval <graph.tg> [--micro-batch K] [--checkpoint]
./tensorgrad bench
make test
make asan
```

## 计算图脚本格式（`<graph.tg>`）

忽略空行与 `#` 注释，每行声明一个节点或元指令（允许乱序声明，解析器须自动执行拓扑排序并拒绝环图）：

1. `INPUT <name> <B> <D> <v_0> ... <v_{B*D-1}>`：必须恰好声明 1 次，`B >= 1, D >= 1`，按行主序给出 `B * D` 个有限浮点数。
2. `LABELS <name> <B> <c_0> ... <c_{B-1}>`：可选分类标签整数向量，长度须等于 `INPUT` 的 `B`。
3. `PARAM <name> <R> <C> <v_0> ... <v_{R*C-1}>`：可学习参数矩阵（`R >= 1, C >= 1`），求导结果按参数名字典序输出。
4. 算子节点（所有节点名全局唯一）：
   - `OP <dst> MATMUL <a> <b>`：矩阵乘 `(R, K) @ (K, C) -> (R, C)`；
   - `OP <dst> ADD <a> <b>`、`OP <dst> SUB <a> <b>`、`OP <dst> MUL <a> <b>`：支持二维广播（每个维度须相等或至少一方为 `1`），反向传播须沿广播轴精确求和归约；
   - `OP <dst> RELU <a>`：逐元素 `max(0, x)`，导数为 `x > 0 ? 1 : 0`；
   - `OP <dst> LAYERNORM <a> <gamma> <beta> <eps>`：`a` 为 `(B, D)`，`gamma` 与 `beta` 为 `(1, D)`，`eps > 0`；逐行计算均值 $\mu$、方差 $\sigma^2$、标准化 $\hat{x} = (x-\mu)/\sqrt{\sigma^2+\varepsilon}$ 与 $y = \gamma \odot \hat{x} + \beta$，反向传播须包含全部均值/方差耦合项并同时计算 `da`、`dgamma`、`dbeta`；
   - `OP <dst> SOFTMAX_CE <logits> <labels>`：`logits` 为 `(B, C)`，`labels` 为长度 `B` 整数标签（每项须满足 `0 <= label < C`），采用 `max-shift` 数值稳定 log-sum-exp，输出 `(1, 1)` 平均交叉熵损失；
   - `OP <dst> MEAN_SQ <a>`：输出 `(1, 1)` 均方损失 $\frac{1}{R \cdot C} \sum a_{i,j}^2$；
   - `OP <dst> CHECKPOINT <a>`：恒等透传算子（形状与值等于 `a`），同时标记该节点为分段检查点边界。
5. `LOSS <node>`：必须恰好声明 1 次，目标节点输出形状须为 `(1, 1)`。

## 微批累积与检查点重计算协议

1. **微批梯度累积（`--micro-batch K`）**：
   - 未指定时默认 `K = B`（整批）；`K` 须为正整数；
   - 将 `INPUT`（及 `LABELS`）沿行维划分为若干连续微批（最后一块长度允许小于 `K`），第 $t$ 块长度记为 $b_t$；
   - 逐微批执行独立前反向计算，并按权重 $b_t / B$ 累加损失与所有 `PARAM` 梯度；对于不含跨样本耦合的算子图，任意 `K` 拆分后的平均损失与全部参数梯度须与整批模式严格对齐。
2. **分段检查点重计算（`--checkpoint`）**：
   - 未开启时前向保存全部中间算子激活；
   - 开启时仅保留检查点边界激活（常驻内存不计 `INPUT`/`PARAM`/`LABELS`），普通中间算子在前向使用完毕后释放；反向传播按分段逆序重计算每段中间激活并统计 `recomputed_ops`（总重计算算子次数）；
   - `peak_activation_bytes` 记录整个单批前反向过程中同时驻留在内存中的中间算子激活张量峰值字节数（每元素 `8` 字节）。

## 命令行协议与输出格式

1. `./tensorgrad eval <graph.tg> [--micro-batch K] [--checkpoint]`：
   - 成功退出码 `0` 输出单行 JSON（`grads` 键按 `PARAM` 名字典序升序排列，值为按行主序展平的浮点数数组）：
     `{"op":"eval","ok":true,"loss":L,"micro_batches":M,"checkpoint":false,"peak_activation_bytes":P,"recomputed_ops":R,"grads":{"W":[...]},"checksum":"<16位小写hex>"}`
   - 任意非法输入（缺失文件、语法错、重复节点名、环图、未知引用、形状或广播不兼容、标签越界、非正 `eps`、`NaN`/`Inf`、缺失或非标量 `LOSS`、多余或非法参数）退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。
2. `./tensorgrad bench`：
   - 构建 `40` 层深残差 `LAYERNORM + MATMUL + ADD + RELU + MATMUL + ADD + SOFTMAX_CE` 网络（每 5 层插入 `CHECKPOINT`，`B=32, D=24, C=8`），依次执行全批全缓存、非整除微批（`K=10`）累积与分段检查点三种模式并交叉校验最大梯度误差与内存压低比例；
   - 退出码 `0` 输出单行 JSON：
     `{"ok":true,"layers":40,"full_peak_bytes":F,"ckpt_peak_bytes":C,"ckpt_mem_ratio":R,"max_grad_diff":E,"recomputed_ops":RO,"checksum":"<16位小写hex>","seconds":S,"peak_rss_bytes":RSS}`
   - 验收指标：`ok == true`、`layers == 40`、`ckpt_mem_ratio <= 0.45`、`max_grad_diff <= 1e-10`、`recomputed_ops > 0`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
