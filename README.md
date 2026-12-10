# pagedkv

分页 KV 缓存连续批处理推理调度仿真器（C++17，无第三方依赖，确定性 CPU 引擎）。

## 构建与命令

```bash
make all      # 生成 ./pagedkv
make test     # 基础回归
make asan     # 地址与未定义行为诊断构建
make bench    # 高压并发压测
```

## 数值规格（必须逐位同源）

- `mix64(x)`：`x += 0x9E3779B97F4A7C15`；`x = (x ^ (x>>30)) * 0xBF58476D1CE4E5B9`；`x = (x ^ (x>>27)) * 0x94D049BB133111EB`；返回 `x ^ (x>>31)`，全程 64 位无符号回绕。
- `unit(a,b,c) = (double)(mix64(mix64(a*2654435761 + b) ^ (c*0x9E3779B97F4A7C15 + 0x165667B19E3779F9)) >> 11) / 9007199254740992.0`。
- 维度 `D` 固定为 8。token 幅度 `amp(tok)` 在 `tok >= 60000` 时为 `20.0`，否则为 `2.5`。
- 序列第 `pos` 位（从 0 起）的 token `t` 投影为：`K[i] = amp(t) + 0.1*(2*unit(t,pos,i+1)-1)`、`V[i] = 2*unit(t,pos,i+65)-1`、`Q[i] = amp(t) + 0.1*(2*unit(t,pos,i+129)-1)`，`i` 取 `0..7`。
- 因果注意力 `O_t = Σ_{j<=t} softmax_j((Q_t · K_j)/sqrt(D)) * V_j`，按 `j` 递增归约。
- 采样：`s = Σ_i O_t[i]*(i+1)`；`code = llround(s*256.0)`；下一 token 为 `1024 + mix64((uint64)code) % 3072`。
- `out_digest`：生成序列每个 token 按 8 字节小端逐字节喂入 64 位 FNV-1a（偏移 `1469598103934665603`，质数 `1099511628211`），输出 16 位十六进制。

## 块池与调度规格

- 物理池含 `total_blocks` 个块，每块 `block_size` 个 token 槽位，各槽位存 `K[D]` 与 `V[D]`（`double`）。
- 整块前缀共享：Prefill 推进到块边界且剩余 prompt 不少于 `block_size` 时，按序列起点到候选块尾的全部 token ID 做链式 FNV-1a 查表，命中则共享该物理块并递增引用计数（整块按 `block_size` 记入该步已用预算，允许略微超出预算上限）；只有恰好填满的块才登记入表，未满的尾块不得被别的分支共享。
- 写时复制：向引用计数大于 1 的尾块追加 token 或分支改写时，必须新分配物理块、拷贝已填槽位后再写入，并递减原块引用计数。
- 分块 Prefill 与连续批处理：每步 `STEP <budget>` 的总 token 预算在队列间共享，长 prompt 自动跨步切块，并与其他请求的 Decode 混批推进；同一步内先尝试换入，再准入等待者，再按请求号升序做 Decode，最后按请求号升序做 Prefill。
- 抢占换出：分配或写时复制遇到块耗尽时，先淘汰引用计数为 0 的冷前缀块；仍不足则抢占优先级最低者（同级取最后进入运行态者，再同则取较大请求号），把其全部槽位持久化到主机侧缓冲并释放物理块，保留精确进度，后续空闲块足够时无损换入；单请求全长超过整池容量时直接拒收。
- 请求完成、`ABORT` 或拒收后必须归还全部独占与共享引用，使持有引用总数回到 0。
- 无论单条独跑、任意 `budget` 分块、混批、命中共享前缀并经历写时复制，还是中途换出再换入，同一请求每个生成步的注意力向量与采样结果都必须与单条离线参考路径的最大绝对误差不超过 `1e-12`，且不得因大 logit 溢出成非有限值。

## CLI

`./pagedkv run <scenario.txt>`：逐行执行场景脚本（空行与 `#` 行忽略），每条命令输出一行 JSON，结束后再输出一行 `summary`。

- `INIT <total_blocks> <block_size> <dim>`：重置引擎，`dim` 必须为 8；缺省为 `64 8 8`。
- `SUBMIT <req_id> <priority> <max_new_tokens> <tok...>`：提交请求，`priority` 越小越先被抢占。输出 `{"op":"submit","req":R,"ok":B,"state":"...","needed_blocks":N}`。
- `FORK <src_id> <new_id> <priority> <max_new_tokens> [tok...]`：以 `src_id` 已物化的 token 前缀与块表派生新请求（共享并递增引用计数），再把可选的追加 token 作为新请求的 prompt 尾部。输出 `{"op":"fork","src":S,"req":R,"ok":B,"shared_blocks":N}`。
- `STEP <budget>` / `RUN_ALL <budget>`：推进一步 / 反复推进到全部结束。输出 `{"op":"step","index":I,"tokens":T,"running":R,"waiting":W,"swapped":S,"settled":D,"preemptions":P,"swap_ins":I2,"free_blocks":F}`、`{"op":"run_all","steps":N,"total_tokens":T,"stalled":S,"preemptions":P,"swap_ins":I}`。
- `ABORT <req_id>`：中止请求并归还块。输出 `{"op":"abort","req":R,"ok":B,"freed_blocks":N,"free_blocks":F}`。
- `INSPECT <req_id>`：输出 `{"op":"inspect","ok":true,"req":R,"state":"...","priority":P,"prompt_len":L,"pos":Q,"generated":[...],"out_digest":"16hex","max_abs_err":E,"preempted":A,"swap_ins":B2,"prefix_blocks":C,"cow_copies":D2,"blocks":N,"needed_blocks":M}`。
- `POOL_STATS`：输出 `{"op":"pool_stats","total":N,"in_use":U,"cached_idle":C,"free":F,"held_refs":H,"leaked_blocks":L,"cached_entries":E}`。
- `summary`：`{"op":"summary","ok":true,"total_blocks":N,"block_size":B,"dim":8,"steps":S,"total_tokens":T,"prefix_hits":P,"preemptions":E,"swap_ins":I,"cow_copies":C,"max_abs_err":M,"leaked_blocks":L,"free_blocks":F,"requests":[<同 INSPECT 字段>]}`。

`./pagedkv bench`：512 块、块长 8 的池上跑 256 个请求（64 组共享 96 token 系统前缀、长短 prompt 混合、含高幅度 token、高显存压力下多次抢占与冷前缀淘汰），并在推进中分三轮派生分支请求，总计不少于 40000 token-step，输出一行 JSON（`requests` 为含分支的请求总数）：`{"ok":true,"requests":N,"done":N,"total_tokens":T,"prefix_hits":P,"preemptions":E,"swap_ins":I,"cow_copies":C,"max_abs_err":M,"leaked_blocks":0,"stalled":0,"steps":S,"digest":"16hex","seconds":X}`。

## 指标要求

- `bench`：`max_abs_err <= 1e-12`、`leaked_blocks == 0`、`stalled == 0`、`prefix_hits > 0`、`preemptions > 0`、`seconds <= 0.70`，外部 `/usr/bin/time -l` 峰值驻留内存不超过 64 MiB。
- `make asan` 全程零告警。
