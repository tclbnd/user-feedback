# crdttext

多副本协同文本编辑 RGA CRDT（逻辑时钟、因果乱序暂存级联、并发同位确定性决胜、幂等去重与墓碑防复活）同步引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all        # 构建 ./crdttext
make test       # 基础用例 + 随机差分 fuzz（乱序/重复/先删后插）
make asan       # ASan + UBSan 回归
make fuzz       # 200 组随机差分（与顺序投递基准逐字节比对）
make fuzz-asan  # 在 ASan 构建上跑 fuzz
./crdttext run <case.txt>
./crdttext bench
```

## 算法与收敛契约（RGA）

- 每个字符节点具有全局唯一 ID `(ts, site)`（`ts >= 1` 为 Lamport 逻辑时钟，`site` 为副本编号 `0..R-1`），虚拟文档头哨兵 ID 为 `(0, 0)`。
- 在同一父节点 `parent` 右侧并发插入的多个子节点，按 ID 严格降序排列（先比较 `ts` 大者在前，若 `ts` 相等则 `site` 大者在前）；整篇文档的可见文本顺序为该有序树的前序遍历（跳过根哨兵与已删除墓碑节点）。
- 每个字符在隐式 Treap 中占用 **open / close 两个标记**，把"子树"表达为一段连续区间：新兄弟节点插入位置由一次 rank 查询加 split/merge 得到，`O(log n)` 完成，无需遍历子树。
- 兄弟关系另用每父节点一棵的 key 有序 Treap 维护，用于定位"比新节点大的最小兄弟"。

## 因果乱序与幂等

- 每个全局操作序号只消费一次，重复投递、重复重传严格无副作用；
- 插入的父节点未到达时按父节点挂起，父节点落地后沿队列级联应用（新插入的子节点继续入队，直到依赖全部满足）；
- 删除的目标未到达时按目标节点挂起，目标插入的瞬间立即置墓碑，因此"先删后插"绝不会让字符复活；
- 墓碑永久留在 Treap 中参与排序与 rank，只从可见文本中排除。

## 质量与性能现状

- `./crdttext bench`：8 副本、40,000 条操作、351,978 次随机乱序 + 10% 重复投递，全部副本逐字节一致、`pending_total == 0`，典型耗时约 0.09s、峰值 RSS 约 29 MiB（预算 0.55s / 48 MiB）。
- `make test` / `make asan` / `make fuzz` / `make fuzz-asan` 均零告警通过；`-Wall -Wextra -Wpedantic` 下无警告。

## 脚本协议（`case.txt`）

每行一条指令，忽略空行与 `#` 注释，首条有效指令须为 `INIT <R>`（`1 <= R <= 16`）：

- `LOCAL_INS <r> <pos> <ascii_word>`：在副本 `r` 当前可见文本的下标 `pos`（`0 <= pos <= text_len`）依次插入 `<ascii_word>` 的每个字符，每个字符按全局自增操作序号 `1, 2, ...` 登记到操作日志，输出 `{"op":"local_ins","replica":r,"first_seq":s0,"last_seq":s1,"count":k}`；
- `LOCAL_DEL <r> <pos> <count>`：删除副本 `r` 当前可见文本自 `pos` 起的 `count` 个字符（`pos + count <= text_len` 且 `count >= 1`），依次登记删除操作序号，输出 `{"op":"local_del","replica":r,"first_seq":s0,"last_seq":s1,"count":k}`；
- `DELIVER <seq> <to_replica>`：将全局序号为 `seq` 的历史操作投递给副本 `to_replica`（允许任意乱序、重复与跨因果投递）；
- `DELIVER_RANGE <s0> <s1> <to_replica> <FWD|REV>`：按正序或逆序将序号 `[s0, s1]` 投递给副本 `to_replica`；
- `SYNC_ALL <FWD|REV|SHUFFLE> [seed]`：将当前全部历史操作按指定顺序（`SHUFFLE` 时需给整数种子并额外夹杂重复投递）投递给所有副本；
- `TEXT <r>`：输出副本 `r` 的可见文本快照 `{"op":"text","replica":r,"text":"...","len":L,"nodes":N,"tombstones":T,"pending":P,"hash":"<16hex>"}`；
- `CONVERGED`：校验全部副本是否逐字节一致且无挂起操作，输出 `{"op":"converged","all_equal":true|false,"pending_total":P,"len":L,"hash":"<16hex>"}`。

输入非法、下标越界、操作序号越界或未 `INIT` 即操作时退出码 `1` 并打印 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./crdttext bench`：8 个副本并发编辑产生 40,000 条操作（含同位竞争插入与删改重叠），分别以互不相同的随机乱序并混入 10% 重复包同步给全部 8 个副本（总投递 `>= 350,000` 次），要求 `ok == true`、`all_equal == true`、`pending_total == 0`、`seconds <= 0.55`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
