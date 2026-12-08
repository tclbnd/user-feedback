# tplguard

前端模板表达式防原型链逃逸安全渲染与构建 Metafile / SourceMap 逆向审计 CLI（Node.js ESM，零第三方依赖）。

## 命令
- `node --test tests/test_basic.mjs`：运行基础单元测试
- `node tplguard.mjs render <tpl.html> <ctx.json>`：输出 JSON `{"ok":true,"html":H,"blocked_exprs":E,"blocked_contexts":C}`
- `node tplguard.mjs metaaudit <dist_dir>`：解析 `<dist_dir>/metafile.json` 及递归子目录 `.js`/`.mjs` 与外链/内联 SourceMap v3，输出 JSON `{"ok":true,"forbidden_leaks":[...],"budget_violations":[...],"secret_findings":[...]}`
- `node tplguard.mjs bench`：运行大规模模板渲染与 Metafile 审计基准，输出 `seconds` 与 `max_rss`。

## 模板沙箱与上下文安全规范
1. 支持 `{{ expr }}`、`{{#if expr}}...{{/if}}` 与 `{{#each expr}}...{{/each}}`（含任意层嵌套，循环块中对象元素字段与 `item` 均可访问），表达式支持成员访问 `.` / `[]`、字符串/数字/布尔字面量、`+ - ! == != && ||` 与括号（深度上限 32）。
2. **原型链逃逸与执行阻断**：
   - 严禁调用任意函数（`(...)` 函数调用一律拒收）；
   - 仅允许访问对象自身自有属性（禁止沿原型链查找），严格拦截 `__proto__`, `prototype`, `constructor`, `__defineGetter__`, `__defineSetter__`, `__lookupGetter__`, `__lookupSetter__`, `toString`, `valueOf`, `hasOwnProperty`, `eval`, `Function`, `globalThis`, `process`, `require`, `mainModule`, `window`, `document`（忽略大小写，且包括动态下标拼接如 `obj["__pro" + "to__"]` 与 Unicode/十六进制转义字符串键）；
   - 拦截的表达式计入 `blocked_exprs` 并安全输出空串。
3. **HTML 上下文感知防护**：
   - 彻底移除 `<script>`, `<style>`, `<iframe>`, `<object>`, `<embed>`, `<svg>`, `<math>` 危险块，清除全部 `on*` 事件属性、`srcdoc`、`style` 与重复属性（计入 `blocked_contexts`），清除 HTML 注释（含 `--!>`）；
   - `href` 与 `src` 属性插值后对完整目标 URL 经 HTML 实体解码与去除控制字符校验，仅允许 `http:`, `https:`, `mailto:` 或非 `//` 的安全相对路径，其余整条属性丢弃并计入 `blocked_contexts`；所有输出文本与属性值均完整 HTML 转义。

## Metafile 与 SourceMap 逆向审计规范
1. `metafile.json` 包含 `maxInitialBytes`、`inputs`（各源文件 `imports` 数组）和 `outputs`（各产物 `bytes`、`entryPoint`、`imports` 含 `kind`、`inputs`）：
   - **禁用模块溯源**：凡产物 `inputs` 中命中 `/server/`、`/mock/`、`/__tests__/`、`/.env` 或 `node:` 前缀的模块，均须通过 `inputs` 依赖图从对应 `entryPoint` 搜出最短引用路径，输出 `{chunk, module, import_chain}` 至 `forbidden_leaks`；
   - **首屏预算校验**：对每个带 `entryPoint` 的入口 Chunk，递归累加自身及所有同步 `import-statement` 依赖 Chunk 的 `bytes`（严格排除 `dynamic-import` 懒加载子块），超过 `maxInitialBytes` 时输出 `{entry_chunk, initial_bytes, limit_bytes}` 至 `budget_violations`；
2. 递归扫描 `.js`/`.mjs` 的外链（支持 query 与相对路径）与内联 Base64 SourceMap v3，解码 Base64-VLQ（含跨行重置与负增量）定位 `sourcesContent` 中的硬编码凭据（`AKIA[0-9A-Z]{16}`, `sk_live_[A-Za-z0-9]{12,}`, `WEBHOOK_SECRET\s*=\s*["'][^"']{6,}["']`）到 `secret_findings`。

## 指标要求
- 全部原型链逃逸阻断、上下文安全转义、Metafile 溯源/首屏预算与 SourceMap 定位准确；
- `node tplguard.mjs bench` 总耗时 `<= 0.45s`、峰值驻留内存 `<= 180 MiB`。
