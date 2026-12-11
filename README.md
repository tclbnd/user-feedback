# gradscale

零依赖多卡混合精度训练梯度归约、动态损失缩放与断点续训仿真运行时（Python 3，标准库实现）。

## 运行方式

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
python3 -m gradscale simulate <config.json>
python3 -m gradscale resume <config.json> <split_step>
python3 -m gradscale bench
```

## 语义规范

- **输入配置（`<config.json>`）**：
  - `world_size`：正整数计算卡数量（`>= 1`，支持奇数与任意非 2 次幂拓扑）；
  - `param_size`：正整数模型参数长度（允许不能被 `world_size` 整除）；
  - `steps`：总优化步数（`>= 1`）；`accum_steps`：每步梯度累积微批次数（`>= 1`）；
  - `lr`：学习率（`> 0`）；`init_scale`：初始损失缩放因子（`> 0`）；
  - `growth_factor`（`> 1.0`）、`backoff_factor`（`0 < b < 1.0`）、`growth_interval`（`>= 1`）、`min_scale`（`> 0`）、`max_scale`（`>= min_scale`）；
  - 可选 `fp16_limit`（默认 `65504.0`）、`seed`（默认 `42`）、`overflow_inject`（列表，元素形如 `{"step": s, "micro": m, "rank": r}`，在指定步、指定微批、指定卡上触发半精度溢出）；
  - 若提供 `custom_micro_grads`（`steps * accum_steps * world_size` 维度的确定性梯度表），则优先使用提供的梯度；否则按确定性伪随机生成器构造各卡微批梯度。
- **跨卡归约与数值稳定性语义**：
  - 每个微批中各卡先将本地梯度乘以当前 `loss_scale` 模拟半精度放大并检测溢出（绝对值 `> fp16_limit` 或非有限值 `inf`/`nan`），再经跨卡环形归约（Ring-AllReduce）求全局均值并累加至各卡梯度缓冲；
  - 跨卡切分必须严格覆盖全部 `param_size` 个元素（含不能被 `world_size` 整除的尾部元素），严禁遗漏或重复累加，每张卡得到的归约均值必须彼此一致且等于真实全局算术平均；
  - 累积满 `accum_steps` 个微批后执行去缩放（除以 `loss_scale * accum_steps`）与全局溢出共识：只要**任意一张卡**在当前步的任一微批中发生过溢出、或归约去缩放后出现非有限值，**所有卡必须一致跳过本次参数更新**，立即清空各卡梯度累积缓冲，将 `loss_scale` 更新为 `max(loss_scale * backoff_factor, min_scale)` 且把连续稳定计数 `growth_tracker` 归零；
  - 若全集群均无溢出，则所有卡以相同有效梯度同步更新参数 `w <- w - lr * g` 并清零累积缓冲，`growth_tracker` 加一；当 `growth_tracker >= growth_interval` 时将 `loss_scale` 更新为 `min(loss_scale * growth_factor, max_scale)` 并把 `growth_tracker` 归零。
- **断点检查点与续训（`resume <config.json> <split_step>`）**：
  - 在完成第 `split_step` 步（`1 <= split_step < steps`）后将所有卡权重、`loss_scale`、`growth_tracker`、已完成步数与统计状态序列化为 JSON 检查点，新建全新运行时实例从检查点反序列化并继续执行剩余步数；
  - 续训完成后的全部卡权重、最终 `loss_scale`、`growth_tracker`、`skipped_steps` 与 `checksum` 必须与一次性连续执行 `steps` 步的 `simulate` 结果逐项完全等价。
- **输出与错误协议**：
  - `simulate` 输出单行 JSON：`{"op":"simulate","ok":true,"world_size":W,"steps":S,"applied_steps":A,"skipped_steps":K,"final_scale":F,"growth_tracker":T,"all_ranks_synced":true,"max_rank_diff":0.0,"weights_head":[...],"checksum":"<16hex>"}`；
  - `resume` 输出单行 JSON：`{"op":"resume","ok":true,"split_step":P,"exact_match":true,"all_ranks_synced":true,"final_scale":F,"checksum":"<16hex>","continuous_checksum":"<16hex>"}`；
  - 缺失文件、非法 JSON、参数越界或未知子命令退出码 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

## 性能基准（`python3 -m gradscale bench`）

执行 5 卡、非整除参数维度 `param_size = 137`、`steps = 60`、`accum_steps = 2` 并注入 12 处单卡溢出与第 27 步断点续训交叉核验，输出单行 JSON：

```json
{"op":"bench","ok":true,"world_size":5,"param_size":137,"steps":60,"applied_steps":48,"skipped_steps":12,"all_ranks_synced":true,"resume_exact_match":true,"checksum":"...","seconds":0.05,"peak_rss_bytes":18000000}
```

要求 `ok == true`、`all_ranks_synced == true`、`resume_exact_match == true`、`seconds <= 0.45`、峰值 RSS `<= 64 MiB`。
