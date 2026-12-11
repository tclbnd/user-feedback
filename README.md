# bundlegraph — 零依赖多入口前端模块图符号级摇树、智能分包与 SourceMap v3 引擎

## 概览

`bundlegraph` 是纯 Node.js ESM 实现的零外部依赖前端模块依赖图分析、符号级 Tree-Shaking、多入口公共 Chunk 拆分、异步懒加载去重与标准 SourceMap v3 Base64-VLQ 映射生成引擎。

## 代码结构

```
src/
  index.mjs           CLI 入口（bundle / bench），严格错误处理
  lib/
    validate.mjs      输入协议结构化校验与跨引用完整性检查
    graph.mjs         模块图、符号可达性 worklist、副作用保留、确定性 DFS 后序
    bundle.mjs        编排：摇树 -> shared/entry/async 分包 -> 校验和
    codegen.mjs       chunk 代码发射与 SourceMap v3 mappings 生成
    vlq.mjs           标准 Base64-VLQ 编码/解码器（含完整 mappings 反解）
    checksum.mjs      64 位 FNV-1a（BigInt，16 位小写 hex）
    bench.mjs         3000 模块内置压测图与全量自检
tests/test_basic.mjs  语义、CLI、SourceMap 与压测目标单测
```

## 运行命令

```bash
node bin/bundlegraph.mjs bundle <spec.json>
node bin/bundlegraph.mjs bench
node --test tests/test_basic.mjs
```

## 输入依赖图协议（`<spec.json>`）

JSON 对象包含：

- `entries`（非空数组）：同步入口模块列表，每项为 `{"name":"main","module":"src/main.js","usedExports":["*"]}`（`usedExports` 为字符串数组，`["*"]` 表示入口需要该模块全部显式/重导出符号；或显式列出需要的导出名列表）；
- `splitConfig`（可选对象）：`{"minChunks":2,"minSize":100}`（默认 `minChunks=2, minSize=100`；满足同时被至少 `minChunks` 个不同同步入口可达且摇树后存活体积 `>= minSize` 字节的非入口模块提取至共享分包）；
- `modules`（非空对象，键为规范模块路径如 `"src/a.js"`）：每个模块定义包含：
  - `sideEffects`（布尔值，默认 `false`）：模块是否含顶层副作用；
  - `sideEffectCode`（可选对象）：`{"code":"...","line":1,"col":0}`，顶层副作用语句及其在原文件的 1-based 行号与 0-based 列号；
  - `symbols`（可选对象，键为模块内部声明符号名）：每项为 `{"code":"...","line":5,"col":0,"deps":["localSym"],"imports":[{"from":"src/b.js","imported":"foo"}]}`：
    - `code`：该符号编译后的单行代码文本；`line`（1-based 原始行号）、`col`（0-based 原始列号）；
    - `deps`：对本模块内其他 `symbols` 的直接依赖；
    - `imports`：对其他模块具名导出的直接依赖（`imported` 可为 `"*"` 表示命名空间整包导入）；
  - `exports`（可选对象，键为对外导出名）：每项为本地符号名字符串（如 `"fnA"`），或重导出对象 `{"from":"src/c.js","imported":"origName"}`；
  - `exportAll`（可选字符串数组）：`export * from "..."` 通配重导出来源模块列表（若本模块已有同名显式 `exports`，本地显式导出优先遮蔽通配重导出）；
  - `sideEffectImports`（可选字符串数组）：裸副作用导入（如 `import "./polyfill.js"`）；
  - `dynamicImports`（可选数组）：动态懒加载边界，每项为 `{"chunkName":"lazyA","from":"src/lazy.js","imported":"*"}`（也可填具名导出名）。

非法输入（文件缺失、JSON 语法错、缺失或空 `entries`/`modules`、引用未知模块或未知内部符号、非法 `minChunks < 2` 或负 `minSize`、多余 CLI 参数等）须退出码 `1` 并向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。

## 核心打包与映射语义

1. **符号级 Tree-Shaking 与副作用保留**：
   - 从每个入口（及每个异步边界）的请求导出符号集合出发，沿本地 `deps`、具名 `imports`、重导出 `exports` 与通配 `exportAll`（自动处理循环引用）做精确符号级可达性传播；
   - 仅保留被标记为存活的符号；对于 `sideEffects: false` 的模块，若零符号存活则整模块彻底剔除；
   - 对于 `sideEffects: true` 的模块，只要从任一入口（经任意 `imports`、`exports`、`exportAll` 或 `sideEffectImports`）存在模块级可达路径，即使零符号被引用也须保留该模块及其 `sideEffectCode`（并激活 `sideEffectCode.deps` / `sideEffectCode.imports` 如有）。
2. **循环依赖确定性初始化顺序**：
   - 各 chunk 内模块按从该 chunk 根节点出发的深度优先后序（DFS post-order，子依赖按模块路径字典序遍历）排布，天然兼容 2-环与多环依赖且输出完全确定。
3. **公共 Chunk 拆包与异步分包去重**：
   - 同步公共分包 `shared` 收录所有被至少 `minChunks` 个不同同步入口可达、且摇树后总代码字节数 `>= minSize` 的非入口模块（若存在则生成名为 `"shared"`、`kind: "shared"` 的分包）；
   - 每个同步入口生成 `kind: "entry"` 分包，排除已归入 `"shared"` 的模块；
   - 每个动态边界生成 `kind: "async"` 分包（名称为 `chunkName`），收录该异步边界独占可达的模块，**严格剔除所有已被 `"shared"` 或发起该动态导入的所属同步入口包收录的模块**（避免重复打包）。
4. **SourceMap v3 Base64-VLQ 编码**：
   - 每个 chunk 的输出 `code` 由各模块存活语句（先 `sideEffectCode` 后按符号名字典序的存活 `symbols`）逐行 `\n` 拼接而成；
   - 必须同步生成标准 SourceMap v3 对象：`{"version":3,"sources":[...],"mappings":"..."}`，每条生成行对应一个以 `;` 分隔的 VLQ 4 元组段 `(genCol=0, sourceIdxDelta, origLine0BasedDelta, origColDelta)`（状态跨行连续累加），保证标准 VLQ 解码器逐行 100% 精确反解回原始 `(source, origLine, origCol)`。

## 输出协议与性能要求

1. `node bin/bundlegraph.mjs bundle <spec.json>`：
   - 退出码 `0` 输出单行 JSON：
     `{"ok":true,"total_symbols":T,"kept_symbols":K,"removed_symbols":R,"shaken_ratio":SR,"chunks":[{"name":"...","kind":"entry|shared|async","modules":[...],"bytes":B,"code":"...","sourcemap":{"version":3,"sources":[...],"mappings":"..."}}],"checksum":"<16位小写hex>"}`
     （`chunks` 按 `kind` 排序 `shared` -> `entry` -> `async`，同类按 `name` 字典序升序）。
2. `node bin/bundlegraph.mjs bench`：
   - 构建 `3000` 模块、4 同步入口、8 个异步懒加载边界、含环依赖与死代码的大规模前端模块图，完成全量摇树拆包并对每个 chunk 的每行 SourceMap 执行独立 VLQ 反解校验与零重复共享模块校验，输出单行 JSON：
     `{"ok":true,"modules":3000,"total_symbols":T,"kept_symbols":K,"shaken_ratio":SR,"shared_modules":SM,"duplicate_shared":0,"sourcemap_checked":SC,"sourcemap_errors":0,"checksum":"<16位小写hex>","seconds":S,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`modules == 3000`、`shaken_ratio >= 0.45`、`duplicate_shared == 0`、`sourcemap_checked >= 1000`、`sourcemap_errors == 0`、`seconds <= 0.45`、峰值 RSS `<= 128 MiB`。

## 实现要点（与协议语义一一对应）

- **可达性 worklist**：以入口/异步边界的请求导出为种子，迭代传播三类请求——具名导出 `req`、本地符号 `loc`、裸副作用 `se`；具名请求经 `resolveExport` 解析本地符号或逐层重导出（显式导出遮蔽 `exportAll`，`exportAll` 按声明顺序回退），环路由 `seen` 集合稳定收束；`imported: "*"` 激活命名空间全部导出。
- **副作用保留**：模块首次可达时，`sideEffects: true` 模块即使零符号引用也整体保留（有 `sideEffectCode` 则连同其 `deps`/`imports` 激活）；`sideEffects: false` 且零存活符号的模块被彻底剔除；`sideEffectImports` 仅在宿主模块可达时生效。
- **确定性初始化顺序**：chunk 内模块采用迭代式 DFS 后序（子依赖按模块路径字典序），天然兼容任意环；shared 包以全部模块名（字典序）为虚拟根，entry/async 以各自根模块出发。
- **分包去重**：shared 仅收录非入口、被至少 `minChunks` 个同步入口可达且摇树后字节数达 `minSize` 的模块；entry 包剔除 shared 模块；async 包剔除 shared 与全部 entry 包已收录模块，保证同一模块不会在任何分包重复出现。
- **SourceMap v3**：每条生成行对应单段 4 元组 VLQ（genCol=0、sourceIdx、origLine0Based、origCol），跨行以 `;` 分隔且 source/orig 状态连续累加、genCol 按规范在行首复位；`vlq.mjs` 内置标准解码器，压测逐行反解并与原始 `(source,line,col)` 精确比对。
- **严格失败**：文件缺失、JSON 损坏、空 `entries`/`modules`、未知模块或内部符号、非法阈值、解析不到的请求导出、chunk 命名冲突等一律以退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。
