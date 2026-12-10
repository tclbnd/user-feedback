# htbqos — 多层层次化带宽保障与赤字字节公平流量整形调度引擎

纯标准 C++17 零外库确定性树形多租户网络流控调度引擎，支持任意深度配额树的硬上限约束、保底优先与空闲额度按优先级权重借还、混合变长报文赤字加权字节公平、运行期动态配额热更新与单流严格保序。

## 构建与测试

```bash
make all        # 编译发布版 ./htbqos
make test       # 运行基础单元测试
make asan       # 使用 ASan/UBSan 编译并运行内存诊断测试
make bench      # 运行 4 层 128 叶 400,000 报文基准压测
```

## CLI 协议

- `./htbqos run <trace.txt>`：按行解析配置树、报文到达、动态更新与排空事件，每次 `DRAIN`/`FINISH` 输出一行 JSON；遇到非法节点拓扑、参数越界（如 `rate > ceil`、`rate == 0`、`prio > 7`、`weight == 0`）、时间倒退或发往不存在/非叶子节点时输出 `{"error":"INVALID"}` 并以退出码 `1` 退出。
- `./htbqos bench`：运行内置 4 层 128 叶子队列、400,000 个变长突发报文与动态调额基准并输出单行 JSON。

## 脚本指令与语义

空行与 `#` 注释行忽略，时间单位为微秒 `us`（非递减 64 位非负整数），速率单位为字节/秒（`bytes/sec`）。

- `NODE <id> <parent> <rate_bps> <ceil_bps> <burst_bytes> <prio> <weight> <qcap_bytes>`：定义树节点。根节点 `id=0, parent=-1` 须首个声明；`rate_bps > 0`、`ceil_bps >= rate_bps`、`burst_bytes > 0`、`0 <= prio <= 7`、`weight >= 1`；叶子节点需 `qcap_bytes > 0`。
- `PKT <arr_us> <leaf_id> <size_bytes> <seq>`：先将仿真推进至 `arr_us`，再将长度 `size_bytes`（`>= 1`）、流序号 `seq` 的报文投入 `leaf_id`；若 `queued_bytes + size_bytes > qcap_bytes` 则尾丢弃并累加丢包统计，否则 FIFO 入队。
- `UPDATE <at_us> <node_id> <rate_bps> <ceil_bps> <burst_bytes> <prio> <weight>`：先推进至 `at_us`，再热更新该节点配额并将现有令牌夹紧至新突发上限。
- `DRAIN <until_us>`：将仿真推进至 `until_us` 并输出汇总 JSON。
- `FINISH`：持续调度直至全部队列清空并输出最终汇总 JSON。

## 调度不变量

1. **祖先上限铁律**：任意节点（含内部汇聚节点与根节点）在任意时刻的累计出向字节均不可突破其 `ceil_bps` 与 `burst_bytes` 构成的令牌包络，跨长空闲区间（如 `10^12 us`）使用 128 位精确微字节防 64 位乘法溢出。
2. **保底优先与空闲借还**：满足自身保底令牌的队列进入保底直发梯队，优先于借用梯队；超保底未超 `ceil` 的队列仅当存在富余祖先令牌时进入借用梯队，按优先级升序与权重赤字字节公平分配。
3. **字节公平与保序**：同优先级内采用字节赤字轮询（量子 `weight * 1500` 字节），64B 小包与 1500B 大包按字节公平分配带宽，且单队列内部严格 FIFO 零乱序。

## 性能与内存门槛

`./htbqos bench` 需满足 `ok == true`、`packets >= 400000`、`fairness_index >= 0.95`、`in_order == true`、`ceiling_violations == 0`、`seconds <= 0.65` 且峰值 RSS `<= 64 MiB`，并在 `make asan` 下零告警。
