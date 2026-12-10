# eevdf

多核虚拟截止时间公平调度器（EEVDF）、分组周期配额限流与互斥锁优先级继承离散事件仿真引擎（C++17）。

## 调度语义与核心不变量

- 虚拟时间基准 `W0 = 1024.0`。每个任务 `tid` 具有：`weight > 0`、`slice_us > 0`、所属分组 `gid`、虚拟运行时间 `v`、合格时间 `ve`、虚拟截止时间 `vd = ve + slice_us * W0 / weight`。
- 当活跃（就绪+运行）任务总权重为 `W`、有 `k` 个核处于忙碌（`k <= n_cpus`）推进 `dt` 微秒时：
  - 全局虚拟时间推进 `V += k * dt * W0 / W`（多核总算力守恒）；
  - 每个正在运行任务 `i` 推进 `v_i += dt * W0 / weight_i`；
  - 活跃任务滞后量 `lag_i = (V - v_i) * weight_i / W0`，全局维持 `sum(lag_i) == 0`。
- 选核调度规则：每当有空闲核或任务唤醒/切片耗尽/放锁/解限时，从未在运行且未受组限流、未阻塞锁的就绪任务中，优先挑选**合格任务**（`ve_i <= V + 1e-9`）里 `vd_i` 最小者（平局按 `tid` 升序）；若此时无任务满足 `ve_i <= V + 1e-9`，退化为选全局 `ve_i` 最小者。若新选任务比某正在运行任务严格更早（同为合格且 `vd_new < vd_run - 1e-9`），执行抢占。
- 时间片刷新：当任务自上次开启切片以来累计运行达 `slice_us` 时，令 `ve_i = v_i`，`vd_i = ve_i + slice_us * W0 / weight_i` 并触发重新调度。
- 睡眠防囤积（Lag Clamping）：任务阻塞/睡眠出队时保存 `lag_i = clamp((V - v_i) * weight_i / W0, -slice_i, +slice_i)` 并更新剩余活跃集合的 `V` 使 `sum(lag) == 0`；再次入队时设置 `v_i = V - lag_saved * W0 / weight_i`、`ve_i = v_i`、`vd_i = ve_i + slice_i * W0 / weight_i` 并同步调整 `V` 维持零和。
- 分组周期配额：组 `gid` 若设置 `quota_us > 0, period_us > 0`，在每个窗口 `[m * period_us, (m + 1) * period_us)` 内所有组员累计实际运行时间不得超过 `quota_us`；耗尽瞬间组内任务全部撤核挂起，直到下一窗口起点自动补满恢复。
- 互斥锁优先级继承：若任务 `B` 在 `LOCK <lid>` 阻塞等待持有者 `A`，则 `A`（及递归等待链上的持有者）临时获得有效权重 `max(w_A, w_B)`、有效合格状态（若 `B` 合格则 `A` 视作合格）与有效截止时间 `min(vd_A, vd_B)`；`UNLOCK <lid>` 后恢复原值并按等待队列中最紧迫任务唤醒下一持有者。

## 命令入口

```bash
make all
make test
make asan
./eevdf run <scenario.txt>
./eevdf bench
```

## 脚本指令集（`scenario.txt`）

- `CPUS <n>`（默认 1）
- `GROUP <gid> <quota_us> <period_us>`（`quota_us=0` 表示不限流）
- `TASK <tid> <gid> <weight> <slice_us> <arrive_us> <steps...>`
  其中 `<steps...>` 为逗号分隔行为序列：
  - `RUN:<us>`：消耗 `<us>` 实际 CPU 时间
  - `SLEEP:<us>`：自当前时刻睡眠 `<us>` 微秒（释放核并触发睡眠 Lag 钳位）
  - `LOCK:<lid>` / `UNLOCK:<lid>`：申请/释放互斥锁 `<lid>`
  - `REPEAT:<n>:<sub1>+<sub2>+...`：将子序列重复 `<n>` 次（如 `REPEAT:20:RUN:500+SLEEP:5000`）
- `SIM_UNTIL <end_us>`（默认跑至全部任务完成）

## 输出格式与性能目标

- `./eevdf run <scenario.txt>` 输出单行 JSON，包含 `ok`、`now_us`、`completed`、`total_tasks`、`context_switches`、`quota_violations`、`max_lag_sum_err`、`tasks`（按 `tid` 升序输出 `run_us`、`finish_us`、`first_resp_us`、`max_wakeup_lat_us`、`p95_wakeup_lat_us`）及 `digest`。
- `./eevdf bench`：4 核、192 任务混合批处理/短交互/高频短睡/限流分组/嵌套互斥锁（合计 >= 200,000 调度事件），要求 `quota_violations == 0`、`max_lag_sum_err <= 1e-6`、短交互 `p95` 响应达标、`seconds <= 0.65`、峰值 RSS `<= 64 MiB`。
