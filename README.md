# loraquant

`python3 -B loraquant_check.py <input.json> [input.json ...]`

每份输入对应 stdout JSON 数组中的一份报告，顺序与参数一致。
退出码 `0` 表示全部报告有效，`1` 表示存在文件、JSON 或结构错误，`2` 表示无参数。

## Input

- 根对象含非空字符串 `name` 与非空数组 `operations`。
- `op` 为 `quantize` 或 `merge_audit`。两者均含下列量化参数。
- `weight` 为非空矩形有限数值矩阵，形状为 `rows × cols`。
- `scheme` 枚举为 `nf4`、`int4_sym`、`int4_asym`。
- `group_size` 与 `dq_block_size` 为正整数，后者可省略，默认 `4`。
- `double_quant` 为可选布尔值，默认 `false`，开启时对 scale 做 8 位二次量化。
- `merge_audit` 另含 `mode`，取 `dequant_then_merge` 或 `merge_then_quant`。
- `adapters` 是对象数组，每项含非空字符串 `name`、正整数 `r`、有限数值 `alpha`，
  非空有限数值矩阵 `A`（`r × cols`）、`B`（`rows × r`）和可选布尔值 `rslora`（默认 `false`）。
- `input_vec` 可省略或为 `null`，提供时为长度 `cols` 的有限数值数组。

## Output

- 报告有 `name: string`、`valid: bool`、`error: string|null`、`results: array`。
- 结果均含输入的 `op`、`ok: bool`、`error_code: null|"SHAPE_MISMATCH"`。
- `quantize` 另含 `scheme: string`、`num_groups: int`、
  `packed_hex: string`（小写十六进制）、`dequantized: number[][]`。
- `merge_audit` 另含 `mode: string`、`merged_dequant: number[][]|null`、
  `output_mse: number|null`、`output_cosine: number|null`。
- 两类结果均含 `mse`、`rmse`、`max_abs_err`、`snr_db`，类型为 `number|null`，量化结果的前三项为数值。
- 浮点结果舍入至六位小数。量化按行优先，先低半字节，`int4_sym` 打包偏移为 8。
- 标准与口径包括 QLoRA（bitsandbytes NF4、中心化 Double Quantization）、LoRA / rsLoRA、
  以原精度合并权重为审计基准，整数半值远离零。
