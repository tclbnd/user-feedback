# quiccong — 零依赖 QUIC 丢包检测、PTO 与 CUBIC 拥塞控制仿真引擎

## 概览

`quiccong` 是纯 C++17 实现的零外部依赖确定性传输层仿真工具，严格遵循 RFC 9000（ACK 范围帧）、RFC 9002（RTT 估计、双阈值丢包检测、PTO 与持续拥塞）以及 RFC 9438（CUBIC 拥塞窗口控制）。

## 构建与运行

```bash
make all
./quiccong sim <trace.txt>
./quiccong bench
make test
make asan
```

## 事件剧本协议（`./quiccong sim <trace.txt>`）

逐行读取事件（忽略空行和 `#` 注释），时间单位均为毫秒（`uint64_t`，单调非递减）。遇到每条 `STAT` 指令向 `stdout` 输出一行 JSON；所有事件执行结束后若合法返回退出码 `0`。遇到任何非法指令、时间倒流、非严格递增包号、区间下溢或非法参数，退出码为 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

### 支持指令

1. `CONFIG <mss> <init_cwnd_pkts> <max_ack_delay_ms> <init_rtt_ms>`（可选，必须位于首条非注释行且最多出现一次；默认 `mss=1200`, `init_cwnd_pkts=10`, `max_ack_delay_ms=25`, `init_rtt_ms=333`；要求 `mss >= 64`, `init_cwnd_pkts >= 2`, `init_rtt_ms >= 1`）。
2. `SEND <time_ms> <pkt_num> <bytes> <ack_eliciting:0|1>`：在 `time_ms` 发送包号为 `pkt_num`（严格递增 `>= 0`）、大小 `bytes`（`>= 1`）的数据包；若 `ack_eliciting=1` 计入在途可确认字节 `bytes_in_flight`。
3. `ACK <time_ms> <largest_acked> <ack_delay_ms> <first_range> [gap1 range1 gap2 range2 ...]`：
   - 遵循 RFC 9000 §19.3.1 ACK Range 编码：
     - 首段确认区间 `[largest_acked - first_range, largest_acked]`（若 `first_range > largest_acked` 则为下溢，报 `INVALID`）；
     - 每对后续 `(gap_i, range_i)` 从上一段下界 `smallest` 跳过 `gap_i + 2` 个包：新上界 `hi = smallest - gap_i - 2`，新下界 `lo = hi - range_i`（任何一步下溢均报 `INVALID`）。
   - 触发 RTT 更新、新确认包结算、双阈值丢包检测、持续拥塞检测与拥塞窗口更新。
4. `TICK <time_ms>`：将仿真时钟推进至 `time_ms`（不得倒流），依次触发到期的基于时间阈值的丢包判定以及到期的 PTO 探测超时事件（每次到期递增 `pto_count` 并累计 `pto_events`）。
5. `STAT <time_ms>`：推进时钟（等同先执行 `TICK <time_ms>`）并输出当前状态单行 JSON：

```json
{"ok":true,"time_ms":120,"cwnd":14400,"ssthresh":18446744073709551615,"bytes_in_flight":0,"smoothed_rtt_ms":40.000,"rttvar_ms":20.000,"min_rtt_ms":40.000,"pto_ms":145.000,"pto_count":0,"pto_events":0,"acked_pkts":10,"lost_pkts":0,"congestion_events":0,"persistent_congestion_events":0}
```

## 核心协议数学规范

1. **RTT 估计（RFC 9002 §5.3）**：
   - 仅当本次 ACK 新确认了 `largest_acked` 且至少包含一个 `ack_eliciting` 新确认包时更新 RTT（记 `latest_rtt = now - sent_time(largest_acked)`）；
   - 首次样本：`min_rtt = latest_rtt`，`smoothed_rtt = latest_rtt`，`rttvar = latest_rtt / 2.0`；
   - 后续样本：`min_rtt = min(min_rtt, latest_rtt)`；`adj_delay = min(ack_delay_ms, max_ack_delay_ms)`；若 `latest_rtt >= min_rtt + adj_delay` 则 `adj_rtt = latest_rtt - adj_delay` 否则 `adj_rtt = latest_rtt`；`rttvar = 0.75 * rttvar + 0.25 * |smoothed_rtt - adj_rtt|`；`smoothed_rtt = 0.875 * smoothed_rtt + 0.125 * adj_rtt`。
2. **双阈值丢包检测（RFC 9002 §6.1）**：
   - 令 `loss_delay = max(1.125 * max(latest_rtt, smoothed_rtt), 1.0)`（未收到首样本前 `smoothed_rtt = init_rtt_ms`, `latest_rtt = init_rtt_ms`）；
   - 任何尚未确认的在途包 `p` 若满足 `p.pkt_num < largest_acked` 且满足下列任一条件即判丢并从 `bytes_in_flight` 扣除：
     - 包号阈值：`p.pkt_num + 3 <= largest_acked`；
     - 时间阈值：`p.sent_time + loss_delay <= now`（含 `TICK` 推进时对 `p.pkt_num < largest_acked` 的到期包判丢）。
3. **PTO 计算与退避（RFC 9002 §6.2）**：
   - 当前 PTO 间隔 `pto_ms = (smoothed_rtt + max(4.0 * rttvar, 1.0) + max_ack_delay_ms) * (1ULL << min(pto_count, 20))`（无首样本前 `smoothed_rtt = init_rtt_ms, rttvar = init_rtt_ms / 2.0`）；
   - 当存在在途 `ack_eliciting` 包时，PTO 基准计时点为最近一次发送的 `ack_eliciting` 在途包时间（或上次 PTO 触发时间）；收到新确认 `ack_eliciting` 包时重置 `pto_count = 0`。
4. **CUBIC 与恢复期防重复减窗（RFC 9002 §7 + RFC 9438）**：
   - `min_cwnd = 2 * mss`，`init_cwnd = init_cwnd_pkts * mss`，`beta = 0.7`，`C = 0.4`；
   - 收到丢包事件时，取本次丢失包中最大的发送时间 `max_lost_sent_time`：
     - 仅当 `max_lost_sent_time > congestion_recovery_start_time`（或尚未进入过恢复期）时触发一次新的拥塞事件（`congestion_events++`）：记录 `congestion_recovery_start_time = now`、`w_max = cwnd`、`cwnd = max(min_cwnd, floor(0.7 * cwnd))`、`ssthresh = cwnd`、`k_sec = cbrt(w_max * 0.3 / (0.4 * mss))`、`epoch_start_ms = now`；同恢复期内（`max_lost_sent_time <= congestion_recovery_start_time`）的后续丢包绝不再削减 `cwnd`；
   - **持续拥塞（RFC 9002 §7.6.2）**：若本次丢失包中存在跨越时间跨度 `>= 3.0 * (smoothed_rtt + max(4.0 * rttvar, 1.0) + max_ack_delay_ms)` 的已丢包对（首样本已获得且存在至少两包丢失），触发持续拥塞：`persistent_congestion_events++`、`cwnd = min_cwnd`、`ssthresh = min_cwnd`、`congestion_recovery_start_time = now`；
   - 新确认字节增长（仅在完成本轮丢包与持续拥塞判定后，统计发送时间 `> congestion_recovery_start_time` 且非恢复期的 `ack_eliciting` 包）：
     - 慢启动（`cwnd < ssthresh`）：`cwnd += acked_bytes`；
     - 拥塞避免（`cwnd >= ssthresh`）：按 CUBIC 目标窗口 `t = (now - epoch_start_ms) / 1000.0`、`w_cubic(t + srtt) = C * mss * (t + srtt - k_sec)^3 + w_max`（若 `w_cubic > cwnd` 则按 `(w_cubic - cwnd) / cwnd * acked_bytes` 增量，并保证不低于 Reno 友好增量 `mss * acked_bytes / cwnd`）。

## 基准命令 `./quiccong bench`

模拟 200,000 个数据包（含乱序多段 ACK、突发丢包风暴、RTT 阶跃抖动及链路黑洞 PTO / 持续拥塞），校验在途字节归零、窗口下界及确定性状态哈希，输出单行 JSON：

```json
{"ok":true,"packets":200000,"acked":...,"lost":...,"congestion_events":...,"checksum":"...","seconds":0.045000,"peak_rss_bytes":16777216}
```

验收指标：`ok == true`、`packets == 200000`、`seconds <= 0.40`、峰值 RSS `<= 48 MiB`。
