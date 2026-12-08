# cspshield

CSS 样式表词法抗变异净化、W3C CSP 多头交集审计与 SourceMap v3 逆向凭据定位 CLI（Node.js ESM，零第三方依赖）。

## 命令
- `node --test tests/test_basic.mjs`：运行基础单元测试
- `node --test tests/test_basic.mjs tests/test_security.mjs`（或 `npm test`）：运行基础测试与全部对抗样本 / CSP 交集 / SourceMap 定位测试
- `node cspshield.mjs sanitize-css <in.css>`：输出 JSON `{"ok":true,"css":S,"dropped_rules":R,"dropped_decls":D,"idempotent":true}`
- `node cspshield.mjs audit <site_dir>`：扫描 `<site_dir>/csp-headers.json` 及递归子目录全部 `.js`/`.mjs`/`.css` 与外链/内联 SourceMap v3，输出 JSON `{"ok":true,"files_scanned":F,"csp_issues":[...],"secret_findings":[...]}`
- `node cspshield.mjs bench`（或 `npm run bench`）：运行大规模 CSS 对抗净化、严格幂等复验与多头 CSP + SourceMap 审计基准，输出 `seconds` 与 `max_rss`（并附带 `csp_issues`、`secret_findings` 等自检字段）。

## CSS 净化安全规范
1. 先词法剥离注释 `/*...*/` 并解码全部反斜杠十六进制/字符转义，再校验规则与声明，确保绝不输出 `<`、`>`、`</style`、`<!--`、`-->`。
2. 仅允许普通样式规则及嵌套深度 `<= 16` 的 `@media` / `@supports` 规则块；拒绝 `@import`、`@charset`、`@namespace`、`@font-face` 等其余 at-rule。
3. 拒绝含敏感属性侧信道选择器（`[value...]`, `[password...]`, `[token...]`, `[secret...]`, `[nonce...]`, `[csrf...]`，忽略大小写）。
4. 仅允许白名单声明属性：`color, background-color, background-image, font-size, font-weight, font-family, line-height, margin, padding, border, border-radius, display, position(禁止 fixed), width, height, max-width, text-align, opacity, gap, flex`；
   - 禁止 `javascript`, `vbscript`, `expression`, `@import`, `behavior`, `-moz-binding`, `data:`, `image-set(`；
   - `url(...)` 仅允许用于 `background-image` 且目标必须严格为无 `..` 的同源静态路径 `/static/[A-Za-z0-9._/-]{1,128}`；
   - 输出须满足 `sanitizeCss(sanitizeCss(x)) === sanitizeCss(x)`。

## 多头 CSP 与 SourceMap 审计规范
1. `csp-headers.json` 的 `headers` 包含多条独立 HTTP `Content-Security-Policy` 策略：
   - 单条策略内重复指令仅首条生效；`script-src`/`object-src` 未声明时回退到同策略 `default-src`，`base-uri` 不回退；
   - 多条独立策略叠加遵循交集语义（仅当全部策略共同允许某危险能力时才报该风险）；
   - 当某策略 `script-src` 含 `'nonce-...'`/`'sha256|384|512-...'` 或 `'strict-dynamic'` 时 `'unsafe-inline'` 被忽略；含 `'strict-dynamic'` 时主机通配符 `*` 与 `http:` 亦被忽略；
   - 需精准输出排序后的 `csp_issues`：`unsafe_inline_script`, `unsafe_eval_script`, `wildcard_script_src`, `http_scheme_allowed`, `missing_object_none`, `missing_base_uri`。
2. 递归扫描产物关联的外链（支持相对路径与查询参数，含 CSS `/*# sourceMappingURL=... */`）与内联 Base64 SourceMap v3，解码 Base64-VLQ（含跨行重置与负增量），定位 `sourcesContent` 中的敏感模式（`AKIA[0-9A-Z]{16}`, `sk_live_[A-Za-z0-9]{12,}`, `SESSION_SECRET\s*=\s*["'][^"']{6,}["']` 归为 `secret_in_source`，硬编码 `nonce-STATIC_[A-Za-z0-9]+` 归为 `static_nonce_leak`）的 1-based `orig_line`/`orig_col`/`gen_line`/`gen_col`。

## 指标要求
- 全部 CSS 变异绕过拦截、W3C CSP 多头交集判断与 SourceMap 逆向定位严格准确；
- `node cspshield.mjs bench` 总耗时 `<= 0.45s`、峰值驻留内存 `<= 180 MiB`。
