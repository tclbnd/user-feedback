# fiberdom

零依赖 Node.js ESM 前端并发可中断虚拟节点树协调器（Fiber Reconciler）、按键最小移动 LIS 差异计算与双阶段原子提交引擎。

## 构建与命令

```bash
node --test tests/test_basic.mjs
node bin/fiberdom.mjs run <case.json>
node bin/fiberdom.mjs bench
```

## 核心规范

1. **多优先级可中断渲染与更新队列 Rebase**：
   - 支持三档优先级车道：`SYNC`（最高）> `USER`（中）> `TRANSITION`（低）；
   - `work` 事件按 `budget` 步数逐步构建挂起工作树（WIP）；渲染阶段严格无副作用，绝不修改已提交 DOM 或触发挂载/清理回调；
   - 低优渲染中途被更高优先级更新打断时，丢弃未完成的低优工作树（`interrupts++`），立即渲染提交高优车道；高优提交后将剩余未处理的低优更新按原入队顺序基于最新提交状态重新变基（Rebase，`rebased++`），绝不丢更新、绝不产生撕裂半成品 DOM。
2. **按键列表 LIS 严格最小 DOM 移动与句柄复用**：
   - 同父节点下带 `key` 子列表比对必须复用同 `(type, key)` 既有节点的 `handleId`（保留节点身份与本地状态），并通过最长递增子序列（LIS）确保 DOM 节点移动次数 `moves` 严格达到理论下界 `reused - LIS`；
   - 遇到同层重复 `key` 时必须记录 `DUPLICATE_KEY` 告警（首次出现的复用旧句柄，后续重复项新建独立句柄），跨类型替换须完整卸载旧子树并挂载新子树。
3. **双阶段原子提交与零泄漏副作用生命周期**：
   - 提交阶段严格先按后序（先子后父）执行所有卸载节点与依赖变化节点的旧副作用清理（`cleanup:<effectId>`），再应用 DOM 变更，最后按挂载先序执行新副作用挂载（`mount:<effectId>`）；
   - 全程保证每条 `mount` 与卸载/更新时的 `cleanup` 严格配对，`active_count` 与最终存活树副作用数精确一致，`leaks == 0`。

## 输入与输出协议（`<case.json>`）

输入 JSON 包含 `initialTree`（节点对象含 `id`、`type`、`key`、`props`、`state`、`effect`、`children`）与 `events` 数组：
- `{"op":"enqueue","target":id,"priority":"SYNC"|"USER"|"TRANSITION","patch":{...}}`：`patch` 支持 `setProps`、`inc`（对数值状态增量累加）、`setState`、`reorderKeys`（按新 `key` 序列重排或增删子列表）、`replaceChildren`、`setEffect`；
- `{"op":"work","budget":N}`：推进最多 `N` 个节点渲染工作单元，若某车道完成则原子提交；
- `{"op":"flush"}`：按优先级顺次排空并提交全部待处理更新。

输出单行 JSON：`{"ok":true,"commits":C,"interrupts":I,"rebased":R,"moves":M,"reused":U,"created":CR,"removed":RM,"warnings":[...],"effects":{"mounts":MN,"cleanups":CL,"active":AC,"leaks":0,"log":[...]},"digest":"...","dom":...}`。输入结构非法、未知操作、未知优先级或不存在目标退出码 `1` 输出 `{"error":"INVALID"}`。

## 性能门槛

- `node bin/fiberdom.mjs bench`：2,000 节点深层树、150 次混合优先级插队更新、千元素列表乱序重排与时间片打断压测，最终 DOM 与同步基线 100% 等价、`moves` 严格最小、`leaks == 0`、`seconds <= 0.60`、峰值 RSS `<= 96 MiB`。
