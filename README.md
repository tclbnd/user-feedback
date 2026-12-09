# mdguard

Markdown 抗变异 XSS 安全渲染与 ESModule / ImportMap / SourceMap 构建逆向审计 CLI（Node.js ESM，零第三方依赖）。

## 命令
- `node --test tests/test_basic.mjs`：运行基础单元测试
- `node mdguard.mjs render <in.md>`：输出 JSON `{"ok":true,"html":H,"dropped_tags":N,"dropped_attrs":M,"dropped_urls":U}`
- `node mdguard.mjs esmaudit <dist_dir>`：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 产物、根目录 `importmap.json`、`env-allowlist.json` 与关联的外链/内联 SourceMap v3，输出 JSON：
  `{"ok":true,"files_scanned":F,"cycles":[...],"unauthorized_externals":[...],"env_leaks":[...],"secret_findings":[...]}`
- `node mdguard.mjs bench`：运行大规模 Markdown 渲染与 ESM 依赖/注释对抗审计基准，输出 `seconds` 与 `max_rss`。

## Markdown 与内嵌 HTML 安全规范
1. **围栏代码块**：支持长度为 3 及以上的 `` ` `` 或 `~` 围栏；闭合围栏必须同字符且长度不少于起始围栏，代码块内容完整 HTML 转义。
2. **链接、图片与引用式定义**：
   - 支持 `[label](dest)`、`![alt](dest)`、引用式 `[label][ref]` + `[ref]: dest` 及自动链接 `<url>`；
   - 目标地址经去除外层 `<...>`、反斜杠反转义、完整 HTML 实体（命名、十进制、十六进制及缺分号数字实体）解码和剥离 ASCII 控制字符（`<=0x20` 与 `0x7F`）后，仅允许 `http:`, `https:`, `mailto:` 或安全相对路径（非 `//` 协议相对路径；且 `#id` 不得命中全局敏感名）；图片额外允许严格 `data:image/(png|jpeg|gif|webp);base64,...`。其余一律丢弃并计入 `dropped_urls`；
   - 合法标签文本、链接地址与图片 `alt` 均须严格 HTML 转义，防止引号属性逃逸。
3. **内嵌 HTML 净化**：
   - 仅允许 `b, strong, i, em, code, del, s, sub, sup, br, hr, span, a, img`；
   - 危险标签（`script, style, iframe, object, embed, svg, math, form, input, button, select, textarea, template, noscript, title, xmp, details, meta, link, base`）连同子树一并彻底移除；其余非白名单标签剥离标签外壳；
   - 清除所有 `on*` 事件属性与重复属性（仅首值有效）、过滤 DOM Clobbering 敏感 `id`（`window, document, location, body, forms, scripts, cookie, domain, parent, top, self, defaultView, createElement, getElementById, __proto__, prototype, constructor`）、清除 HTML 注释（含 `--!>`）、最大嵌套深度 64。

## ESM 依赖图与构建审计规范
1. **词法级静态与动态导入提取**：跳过行注释、块注释、单/双引号与模板字符串中的伪 `import`/`export` 字面量，准确提取静态 `import`/`export ... from`、副作用 `import "x"` 与动态 `import("x")`。
2. **ImportMap 规范解析**：优先按当前模块路径匹配 `scopes`（最长前缀优先），再回退 `imports`（精确匹配优先于最长 `/` 前缀匹配）；
   - 解析为 `http(s)://` 且 origin 不在 `allowedOrigins` 的记录到 `unauthorized_externals`（`{from, spec, resolved}`）；
   - 模块内部环路按最小节点旋转为规范串 `"a.mjs -> b.mjs"` 去重升序输出至 `cycles`。
3. **环境白名单与 SourceMap 逆向定位**：
   - `env-allowlist.json` 的 `exposed` 中非 `PUBLIC_`/`VITE_` 前缀键输出至 `env_leaks`；
   - 扫描外链（支持相对路径与查询参数）及内联 Base64 SourceMap v3，通过 Base64-VLQ（含跨行重置与负增量）精确定位 `sourcesContent` 中的敏感凭据（`AKIA[0-9A-Z]{16}`、`sk_live_[A-Za-z0-9]{12,}`、`PRIVATE_KEY_[A-Za-z0-9]{8,}`、`DB_PASSWORD\s*=\s*["'][^"']{6,}["']`）到 `secret_findings`（`{bundle, source, orig_line, orig_col, gen_line, gen_col, snippet}`，全部 1-based）。

## 指标要求
- 全部 Markdown/HTML 变异对抗与 ESM/ImportMap/SourceMap 审计严格准确；
- `node mdguard.mjs bench` 总耗时 `<= 0.45s`、峰值驻留内存 `<= 180 MiB`。
