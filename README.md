# saeprune

模型可解释性平台的稀疏自编码器（SAE）审计模块：对一批残差流激活做稀疏编码与重构，
统计稀疏度和死特征，并支持死特征重采样与特征吸收分析。

    python3 saeprune_check.py <fixture.json>

仅用 Python 3.9+ 标准库，读取 UTF-8，输出单行 JSON。
成功退出 0，数据错误退出 1，用法错误退出 2。

## 夹具

- sae：arch 为 jumprelu（需 threshold，非负）或 topk（需整数 k，1 ≤ k ≤ 特征数）；
  W_enc、W_dec 每行对应一个特征，b_enc 长度为特征数，b_dec 长度为输入维度。
- inputs：非空激活向量数组。
- resample（可选）：draws 为 [0,1) 内的均匀数，按死特征编号升序逐个取用。
- absorption（可选）：probe 方向、逐条布尔 labels、main_cos 与 absorb_cos（均在 [-1,1]）。

## 报告

arch、n_inputs、d_in、d_sae；codes 为每条输入按特征编号排列的非零激活 {feature, value}；
mse（逐元素）、fvu、l0、fire_rate、dead。
resample 含 loss_mass、alive_enc_norm 和 assignments（feature、sample、W_enc、W_dec、b_enc）；
absorption 含 main_features、positives、false_negatives、absorbed、absorption_rate、absorbing_features。
未请求或无法计算的字段为 null。

遵循 Rajamanoharan 等 JumpReLU SAE（2024）、Gao 等 TopK SAE（2024）、
Bricken 等《Towards Monosemanticity》（2023）的重采样和 Chanin 等（2024）的特征吸收定义。

错误码：BAD_FIXTURE、BAD_SAE、BAD_INPUT、BAD_RESAMPLE、BAD_ABSORPTION。

## 测试

仅用标准库的离线单元测试（含 `fixtures/basic.json`、`fixtures/topk_audit.json`
的端到端断言、两种架构的前向/并列取舍、FVU、重采样抽样与吸收分析分支、
全部错误码和 CLI 退出码）：

    python3 -m unittest discover -s tests -v

约定：TopK 编码器按 Gao 等（2024）在 `x - b_dec` 上计算预激活并取最大的 k 个
原始值，预激活并列时特征编号小者优先；JumpReLU 沿用 `pre >= threshold`
放行且激活值为原始 `pre`；`mse` 为批 × 输入维的逐元素均方误差，
`fvu = 重构平方误差和 / 输入相对逐维均值的方差和`（分母为 0 时为 null）；
重采样的 `draws` 与升序死特征一一对应，按损失质量逆 CDF 抽样，
新 `W_enc`/`W_dec` 取采样中心化激活的单位方向、`b_enc` 置 0。
