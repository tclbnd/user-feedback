# rxgraph

细粒度响应式信号依赖图与无闪烁（Glitch-Free）惰性拓扑求值引擎（Node.js ESM，零外部依赖）。

## 核心机制与语义契约

引擎维护三类节点：源状态 `SIGNAL`、派生计算 `COMPUTED`、副作用监听 `EFFECT`，核心契约如下：
- **无闪烁与惰性求值**：采用三态标记（`CLEAN` / `CHECK` / `DIRTY`）+ 输出版本号机制。更新源信号若与旧值 `Object.is` 相等则直接空操作；否则向下游传播脏态，在读取 `COMPUTED` 或刷新 `EFFECT` 时按需拉取计算，确保菱形汇聚节点仅重算一次且永不观测中间不一致状态。
- **值相等短路剪枝**：当 `COMPUTED` 重算结果与上次缓存值 `Object.is` 相等时，不递增其输出版本号；下游处于 `CHECK` 态的节点核验所有依赖版本号未变化时直接回切 `CLEAN`，跳过自身回调执行。
- **动态依赖自动退订与卸载清理**：每次重算精确记录本轮实际读取的依赖集合，自动解除旧分支不再读取的双向边；`DISPOSE <eff>` 彻底移除监听及其上游边，防止悬空引用和僵尸唤醒。
- **嵌套批量事务**：`BATCH_BEGIN` / `BATCH_END` 支持任意深度嵌套，所有副作用延迟至最外层事务结束时统一去重刷新一次；事务执行期间 `GET` 仍须实时按需返回最新一致值。
- **环路检测与故障自愈**：遇到静态或动态切换形成的循环依赖，必须立刻抛出/返回 `cycle` 错误而不得栈溢出，并完整清理求值栈状态，使上游解除环路后可无损恢复正常求值。

## 命令入口与表达式脚本协议

```bash
make all
make test
node src/rxgraph.mjs run <ops.txt>
node src/rxgraph.mjs bench
```

`ops.txt` 支持的指令（每行一条，忽略空行与 `#` 注释）：
- `SIGNAL <name> <number>`：创建源信号
- `COMPUTED <name> <expr>`：创建派生计算节点，`<expr>` 支持嵌套表达式：
  - 常量数字、`get(node)`、二元运算 `add(a,b)` / `sub(a,b)` / `mul(a,b)` / `div(a,b)` / `mod(a,b)`
  - 比较与逻辑：`eq(a,b)` / `gt(a,b)` / `lt(a,b)`（返回 `1` 或 `0`）
  - 惰性条件分支：`if(cond, thenExpr, elseExpr)`（仅求值被选中的分支，用于动态依赖切换！）
- `EFFECT <name> <targetNode>`：订阅并记录 `<targetNode>` 每次变化后的值（创建时立即同步执行一次以建立初始依赖）
- `SET <name> <number>`：更新源信号
- `GET <name>`：读取任意节点当前值（输出单行 JSON，若成环返回 `{"op":"get","name":...,"ok":false,"error":"cycle"}`）
- `BATCH_BEGIN` / `BATCH_END`：开启/提交嵌套批量事务
- `DISPOSE <name>`：卸载指定 `EFFECT`
- `STATS`：输出所有节点的 `evals`、`runs`、`subscribers`、`log` 及全局摘要 JSON

## 性能门槛

- `node src/rxgraph.mjs bench`：2,000 节点 4 层交错菱形依赖图、40,000 次混合单点/批量更新、动态分支切换与环路恢复，要求 `ok == true`、`glitches == 0`、`redundant_evals == 0`、`stale_leaks == 0`、`cycle_recoveries == 20`、`seconds <= 0.60`、峰值 RSS `<= 144 MiB`。
