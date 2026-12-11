# raftsim

确定性多节点 Raft 共识协议复制状态机与日志压缩快照仿真引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./raftsim run <case.txt>
./raftsim bench
```

`cxxwrap.sh` / `pywrap.sh` 是对 `c++` / `python3` 的透明包装：仅在检测到受限
沙箱默认临时目录不可被工具链使用时把 `TMPDIR` 指向可写的工作区临时目录；普通
环境下对应路径不存在，行为与直接调用编译器/解释器完全一致。

额外的对抗性测试（`make all` 后通过 `pywrap.sh` 运行）：

```bash
./pywrap.sh tests/fuzz_check.py 300      # 300 组随机分区/切主/宕机/截留混乱场景
./pywrap.sh tests/fuzz_snapshot.py       # 120 组高频快照压缩 + 副本抖动场景
./pywrap.sh tests/fuzz_asan.py           # 80 组场景在 ASan/UBSan 下运行
```

## 输入协议（`case.txt`）

每行一条指令，忽略空行与 `#` 注释，首条有效指令须为 `INIT <N>`（`3 <= N <= 9`）：

- `INIT <N>`：初始化 `N` 节点集群（节点编号 `0..N-1`，初始均为 `FOLLOWER`、`term=0`、`commit_index=0`、`last_applied=0`，状态机为 `string -> int64` 键值存储）。
- `START_ELECTION <node>`：令在线节点 `node` 递增任期、投自己一票、转为 `CANDIDATE` 并向所有其他节点发送 `RequestVote` RPC。
- `PROPOSE <node> <key> <SET|ADD> <val>`：向节点 `node` 提交一条写指令（`SET` 覆写、`ADD` 累加，初值视为 `0`）。仅当 `node` 在线且为 `LEADER` 时接收并追加本地日志、立即向其他节点广播 `AppendEntries`，输出 `{"op":"propose","accepted":true|false,"node":id,"term":T,"index":idx}`（拒绝时 `index` 为 `0`）。
- `STEP <ticks>`：推进 `ticks` 个逻辑时钟拍（`1 <= ticks <= 10000`）。每拍投递当前待送达队列中未被分区丢弃且未被 `HOLD` 截留的消息，并由各在线 `LEADER` 向其余节点发送一轮 `AppendEntries` 或 `InstallSnapshot`（用于心跳、日志追平、冲突快速回退及提交推进）。
- `PARTITION <g1> | <g2>`（可含多组，用 `|` 分隔，组内逗号分隔节点 ID，须覆盖全部 `0..N-1` 且无重复）：设定网络分区，仅同组节点互通，跨组消息直接丢弃。
- `HEAL`：恢复全网互通。
- `HOLD <from> <to>`：截留此后从 `from` 发往 `to` 的所有 RPC（暂存队列，不立即投递）。
- `RELEASE <from> <to>`：将先前截留的 `from -> to` 消息按顺序重新放回待投递网络队列（若未分区则在后续 `STEP` 中送达）。
- `CRASH <node>`：节点宕机，清空易失运行状态（`role`、`commit_index`、`last_applied`、`next_index`、`match_index` 等），保留持久化状态（`current_term`、`voted_for`、`log`、`snapshot`），不收发任何消息。
- `RECOVER <node>`：节点重启恢复为 `FOLLOWER`，恢复持久化状态及快照内容，重新参与消息收发。
- `SNAPSHOT <node> <index>`：令在线节点 `node` 在已应用位置 `index`（须满足 `snap_index < index <= last_applied`）生成状态机快照并截断 `1..index` 的日志，输出 `{"op":"snapshot","ok":true|false,"node":id,"last_index":si,"last_term":st,"log_len":len}`。
- `GET <node> <key>`：读取节点 `node` 当前已应用状态机中 `key` 的值，输出 `{"op":"get","node":id,"key":"k","found":true|false,"value":v}`。
- `STATE`：输出全集群状态与安全不变量校验 JSON，含 `nodes` 列表（每节点含 `id`、`alive`、`role`、`term`、`voted_for`、`commit_index`、`last_applied`、`snap_index`、`snap_term`、`last_log_index`、`last_log_term`、`kv_hash`）、`rpc_count` 以及 `invariants`（`election_safety`、`log_matching`、`state_machine_safety`、`committed_monotonic`）。

输入格式非法、节点编号越界或未 `INIT` 即操作时退出码 `1` 并打印 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 核心共识与安全不变量

1. **选举安全与日志最新性**：任期单调不降；每任期每节点至多投出一票（持久化）；仅当候选人日志至少与投票者同样新（`lastLogTerm` 更大，或同任期且 `lastLogIndex >=`）才授予选票；任何任期内至多产生一个 `LEADER`。
2. **仅提交当前任期日志（Figure 8 规则）**：`LEADER` 只能对**当前任期**且已被多数派（`> N/2`）复制的日志条目推进 `commit_index`，严禁仅因多数派复制就提交旧任期残留日志。
3. **冲突日志快速回退**：`AppendEntries` 发生日志不匹配时，响应须携带冲突任期与该任期首条索引（或日志长度）使 `LEADER` 在常数轮内跳过整个冲突任期，避免逐条回退导致高延迟。
4. **快照截断与 `InstallSnapshot`**：当 `next_index <= snap_index` 时 `LEADER` 自动发送 `InstallSnapshot`，跟随者须正确拒绝过期快照（`last_included_index <= commit_index`）、原子安装快照状态并妥善处理快照后重叠日志后缀。

## 性能与质量要求

- `./raftsim bench`：5 节点集群承受 5,000 条写入、30 次混合网络分区/切主/宕机恢复与定期日志快照压缩压测，要求 `ok == true`、四大安全不变量全真、全节点最终 `kv_hash` 一致、`seconds <= 0.55`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
