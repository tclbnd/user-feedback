# raftlog — 零依赖确定性 Raft 一致性日志复制、快照压缩与崩溃恢复仿真引擎

## 概览

`raftlog` 是纯 C++17 实现的零外部依赖分布式一致性协议仿真与验证引擎，按标准 Raft 共识语义在确定性离散网络中运行多节点键值状态机复制、主节点选举、日志冲突修复、周期性日志快照压缩与 `InstallSnapshot` 同步，以及节点崩溃与持久化恢复。

## 构建与运行

```bash
make all
./raftlog simulate <scenario.jsonl>
./raftlog bench
make test
make asan
```

## 事件脚本协议（`<scenario.jsonl>`）

每行是一个单行 JSON 对象（忽略空行），按顺序执行。所有场景第一条有效事件必须为 `init`：

1. `{"op":"init","nodes":N}`
   - `N` 为 `[3, 9]` 范围内的奇数，初始化节点 `0..N-1`。每个节点初始处于 `follower` 角色、`term=0`、`voted_for=-1`、`snapshot_index=0`、`snapshot_term=0`、`commit_index=0`、`last_applied=0`，仅含索引 `0` 哨兵日志条目。
2. `{"op":"partition","groups":[[0,1],[2,3,4]]}`
   - 设置当前网络连通分组；仅同组内节点间允许投递消息。若 `groups` 为空数组或仅含全部节点的一组，表示恢复全连通。所有节点编号须合法且不重复出现于多个分组。
3. `{"op":"start_election","node":i}`
   - 仅当节点 `i` 在线时生效：将 `current_term` 加 `1`，切为 `candidate`，为自己投票并持久化，同时向所有其他节点入队 `RequestVote` 消息。
4. `{"op":"propose","node":i,"cmd":"PUT k v"}` 或 `"DEL k"`
   - 仅当节点 `i` 在线且为 `leader` 时，追加 `(current_term, cmd)` 至本地持久化日志并计数接受；否则忽略该提案。
   - `cmd` 仅支持 `PUT <key> <value>`（将键设为值）与 `DEL <key>`（删除键，不存在则无操作）。
5. `{"op":"replicate","node":i}`
   - 仅当节点 `i` 在线且为 `leader` 时，向每个其他节点发送同步消息：若 `next_index[p] <= snapshot_index`，入队一条 `InstallSnapshot` 消息；否则入队一条 `AppendEntries` 消息（携带 `prev_log_index = next_index[p] - 1`、`prev_log_term`、从 `next_index[p]` 起的连续条目与 `leader_commit`）。
6. 消息投递与网络对抗控制：
   - `{"op":"deliver_one"}`：从队头取出并投递一条消息（若发送或接收节点离线或处于不同分区则丢弃；处理后产生的新响应消息追加至队尾）。
   - `{"op":"deliver_back"}`：从队尾取出并投递一条消息（模拟逆序/乱序到达）。
   - `{"op":"deliver_all","max_steps":K}`：持续从队头投递直至队列清空或达到 `K` 步（`K` 默认 `10000`，允许 `1..100000`）。
   - `{"op":"deliver_reverse","max_steps":K}`：持续从队尾投递直至队列清空或达到 `K` 步。
   - `{"op":"drop_front"}` / `{"op":"drop_back"}`：丢弃队头或队尾一条消息（队空无操作）。
   - `{"op":"duplicate_front"}`：复制当前队头消息一份并追加到队尾（模拟网络重传，队空无操作）。
7. `{"op":"snapshot","node":i,"index":idx}`
   - 节点 `i` 在线且 `snapshot_index < idx <= last_applied` 时，将截至 `idx` 的当前状态机映射持久化为快照（更新 `snapshot_index`、`snapshot_term`、`snapshot_kv`），并裁剪掉 `<= idx` 的前缀日志，仅保留以 `idx` 为基准哨兵的后缀日志；若 `idx` 超出 `last_applied` 或 `<= snapshot_index` 则无操作。
8. `{"op":"crash","node":i}` 与 `{"op":"restart","node":i}`
   - `crash` 使节点 `i` 下线并清空其易失内存状态（角色、易失 `commit_index`、`last_applied`、`next_index`、`match_index`、`votes_granted` 与内存 KV 映射），**持久化状态（`current_term`、`voted_for`、`log`、`snapshot_index`、`snapshot_term`、`snapshot_kv`）必须保留**。
   - `restart` 使离线节点重新上线：切回 `follower`，完整载入持久化状态，恢复 `kv = snapshot_kv`、`commit_index = snapshot_index`、`last_applied = snapshot_index`（未压缩日志需等后续提交确认再按序应用）。
9. `{"op":"tick_apply"}`
   - 推动所有在线节点将 `(last_applied, commit_index]` 区间内尚未应用的日志条目按索引顺序应用到各自 KV 状态机，同时审计安全性不变量。

## 核心一致性语义规范

1. **选举安全与日志新鲜度**：
   - 每个节点在任一任期内最多只能投给一个候选人，且投票记录 `voted_for` 必须在发出赞成票前持久化，崩溃重启后不得丢失。
   - 候选人日志至少与投票者一样新：当且仅当 `cand_last_term > my_last_term` 或（`cand_last_term == my_last_term && cand_last_index >= my_last_index`）。
   - 任意节点收到 `term > current_term` 的请求或响应时，须立即更新 `current_term = term`、切换为 `follower`、将 `voted_for = -1` 并持久化。
2. **日志匹配与乱序截断保护**：
   - `AppendEntries` 必须验证本地在 `prev_log_index` 处存在日志（或恰好等于 `snapshot_index`）且任期等于 `prev_log_term`；若请求 `prev_log_index < snapshot_index`，须安全处理重合部分或返回有效匹配进度，绝不得越界访问。
   - 当本地已有后续日志与请求条目对比时，仅在遇到「相同索引但任期不同」的冲突条目时才截断该冲突点及之后的所有条目，再追加剩余新条目；若请求条目是本地日志的前缀（例如延迟重传的历史心跳/旧复制包），**严禁截断本地已有的后续合法日志**。
   - `commit_index` 更新须满足 `if leader_commit > commit_index: commit_index = max(commit_index, min(leader_commit, prev_log_index + entries.size()))`，绝不回退。
3. **当前任期提交规则**：
   - Leader 推进 `commit_index` 到索引 `N > commit_index` 时，除要求多数派（含自身）`match_index >= N` 外，**必须同时满足 `log_term(N) == current_term`**；历史任期的日志只能随当前任期新条目提交而间接提交。
4. **快照安装与防倒退**：
   - 收到 `InstallSnapshot` 时，若 `req.term < current_term` 直接拒绝；若 `req.last_included_index <= snapshot_index` 或 `req.last_included_index <= commit_index`，视为过期滞后快照必须直接忽略并回复当前任期，**严禁回退 `snapshot_index`、`commit_index`、`last_applied` 或 KV 状态**。
   - 安装新快照时，若本地日志在 `last_included_index` 处存在且任期与 `last_included_term` 相同，则保留其后的日志条目；否则清空旧日志并以 `(last_included_index, last_included_term)` 作为新哨兵。随后同步更新 `snapshot_kv`、`kv`、`commit_index = max(commit_index, last_included_index)` 与 `last_applied = max(last_applied, last_included_index)`。

## 命令行输出与错误处理

1. `./raftlog simulate <scenario.jsonl>` 成功退出码 `0`，输出单行 JSON：
   `{"ok":true,"nodes":N,"events":E,"leaders_by_term":{...},"committed_count":C,"safety":{"election_safety":true,"log_matching":true,"leader_completeness":true,"state_machine_safety":true},"node_states":[{"id":0,"alive":true,"role":"leader","term":T,"voted_for":V,"commit_index":CI,"last_applied":LA,"snapshot_index":SI,"snapshot_term":ST,"last_log_index":LI,"last_log_term":LT,"kv_hash":"<16hex>"},...],"checksum":"<16hex>"}`
   - `kv_hash` 为按字典序遍历节点当前 KV 映射（每项 `key + "=" + val + "\n"`）计算的 64 位 FNV-1a 十六进制小写摘要；
   - `committed_count` 为全集群历史至少在一个在线节点上已应用到的最大提交日志索引（或去重已提交日志总数）；
   - `safety` 四项布尔值须全程持续审计：
     - `election_safety`：同一任期内至多只有一个节点成为过 `leader`；
     - `log_matching`：任意时刻任意两节点若在同一索引存在日志且任期相同，则各自持有范围内的公共前置条目命令与任期完全一致；
     - `leader_completeness`：任一新当选 `leader` 的日志必须完整包含此前已被提交的所有条目（含已压缩入快照范围）；
     - `state_machine_safety`：任意两节点在相同日志索引位置应用到状态机的指令完全一致。
2. `./raftlog bench` 成功退出码 `0`，输出单行 JSON：
   `{"ok":true,"nodes":5,"steps":3000,"committed":C,"snapshots":S,"restarts":R,"safety_violations":0,"kv_hash":"<16hex>","checksum":"<16hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`nodes == 5`、`steps == 3000`、`committed >= 250`、`snapshots >= 8`、`restarts >= 10`、`safety_violations == 0`、重复运行 `checksum` 与 `kv_hash` 完全一致、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`。
3. 任何非法参数、多余参数、缺失文件、非法 JSONL、未先 `init`、非法节点编号或越界参数：退出码 `1`，向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。
