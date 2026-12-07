# pucttree

## CLI

`python3 -B pucttree_check.py [--json] fixture.json`
stdout 始终使用 JSON。成功 0，夹具错误 1（仅 `error`），用法错误 2。

## 输入 Schema

- 顶层 `name/root/nodes/config`，节点表以字符串 ID 为键。
- 节点含 `children/value/terminal`；value 是统一根视角的过程值。
- 非终止节点按 children 顺序给 `priors` 或 `logits`，二选一。
- priors 非负，总和容差 1e-6；终止节点无子节点及先验。
- config 含 `simulations/batch_size/c_puct/virtual_loss`。
- FPU 字段 `fpu_mode/fpu_value/fpu_reduction`。
- 可选 `temperature`（默认 1，仅 logits）和 `root_uniform_mix`（默认 0）。

## 输出 Schema

- `name/error/waves/virtual_loss_collisions/nodes/best_action/best_path`。
- waves 按尝试波次分组，条目为 `path/kind`，从根开始。
- kind 取 `expand/terminal/collision`。nodes 仅列已访问节点，按 ID 升序。
- nodes 条目含 `id/visits/mean_value`，无首选动作时为 null。
- FPU fixed 用 fpu_value；reduction 从父节点真实均值按已有效访问子边的先验质量平方根折减。
- 选择分不舍入，从最高分 1e-12 容差内取 ID 最小的子节点。
- mean_value 保留六位小数，首选路径依次按访问量降序、舍入均值降序、ID 升序。

## 错误与文献

错误检查顺序为 `INVALID_FIXTURE/BAD_CONFIG/MISSING_NODE/NOT_A_TREE/BAD_PRIORS`。
AlphaZero PUCT：Silver 等，arXiv:1712.01815。
Virtual Loss：Silver 等，AlphaGo Zero，doi:10.1038/nature24270。
