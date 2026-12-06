# cachebp · 推理服务前缀缓存断点计费与规划

缓存条目新鲜度参照 RFC 9111 §4.2 按存活时长判定，断点、回看与分档计费语义参照公开的 prompt caching 文档，默认值以本仓库为准。

## 命令行

```bash
python3 -B cachebp_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空 `name`、`pricing`、非空 `turns`，可选 `min_cacheable`（正整数，默认 `1024`）、`lookback`（正整数，默认 `20`，含断点块自身）与 `plan`（默认 `null`）。
- `pricing` 为 `{base_per_mtok, write_5m: 1.25, write_1h: 2.0, read: 0.1}`：`base_per_mtok` 为每百万输入 token 的正数单价，其余为非负倍率。
- `turns[i]` 为 `{at, blocks, breakpoints: []}`：`at` 为单调不减的非负整数秒；`blocks` 为有序非空列表，每项 `{id, tokens}` 加 `hash` 或 `text` 二者之一，`id` 本轮唯一，`tokens` 为正整数；`breakpoints` 至多 4 个不同块的 `{block, ttl}`，`ttl` 取 `5m`（300 秒）或 `1h`（3600 秒），`1h` 断点不得位于 `5m` 断点之后。
- `plan` 为 `{candidates, max_breakpoints: 4, ttls: ["5m", "1h"]}`，`candidates` 为至多 10 个互不相同、至少在一轮出现的块 id。

## 口径

- 缓存键为首块到该块的内容哈希前缀链，每轮读取各断点回看窗口内最长的新鲜前缀，命中会续期，条目按写入档位的 TTL 过期。
- 读取位置之后的断点按各自档位写入增量 token，前缀低于 `min_cacheable` 的断点不写，其余为未缓存 token（倍率 1）。
- 金额为加权 token 数 × `base_per_mtok` / 10^6，十进制精确计算，按 6 位小数四舍五入（ROUND_HALF_UP），合计先累加后舍入。
- `plan` 在各轮把出现的候选块设为断点，枚举 0 至 `max_breakpoints` 个候选与档位，跳过档位顺序违规的组合，从空缓存回放取合计最低者；平局取断点少、`1h` 少、（候选下标, 档位 `5m` 先）序列字典序小者。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, turns, totals, plan}`，无效时后三项为 `null`。
- `turns[i]` 为 `{at, hit_block, read_tokens, write_5m_tokens, write_1h_tokens, uncached_tokens, cost}`，未命中时 `hit_block` 为 `null`；`totals` 为后五项合计。
- `plan` 未请求为 `null`，否则 `{breakpoints: [{block, ttl}], total_cost, baseline_cost, saving, evaluated}`：断点按候选下标排列，`baseline_cost` 即 `totals.cost`，`saving` = `baseline_cost - total_cost`，`evaluated` 为参与比较的组合数。
