# htmlguard

HTML/SVG 抗变异 XSS 净化器与 SourceMap v3 泄露逆向审计 CLI（Node.js ESM，无第三方依赖）。

## 命令
- `node --test tests/test_basic.mjs`：运行基础单元测试
- `node htmlguard.mjs sanitize <in.html>`：输出 JSON `{"ok":true,"html":S,"dropped_tags":N,"dropped_attrs":M,"idempotent":true}`
- `node htmlguard.mjs mapaudit <dist_dir>`：扫描 `<dist_dir>` 下的 JS/MJS/CSS 构建产物与 SourceMap（外链与 `data:...;base64,...` 内联映射），解码 SourceMap v3 Base64-VLQ `mappings` 并定位泄露的 `sourcesContent` 与敏感片段，输出 JSON：
  `{"ok":true,"files_scanned":F,"maps_found":M,"inline_maps":I,"findings":[...]}`
  每条 `finding` 包含：`{"bundle":B,"map_source":MS,"kind":K,"source":SRC,"orig_line":OL,"orig_col":OC,"gen_line":GL,"gen_col":GC,"snippet":SN}`（所有行号/列号均为 1-based；按 `(bundle, source, orig_line, orig_col, kind)` 升序输出）。
  审计的 `kind` 包括：
  - `inline_sourcemap`：产物包含内联 base64 `sourceMappingURL`
  - `external_sourcemap`：产物包含外链 `sourceMappingURL`（即使带 query/相对路径或编码）
  - `sources_content_leak`：解析到的 SourceMap 包含非空 `sourcesContent`
  - `secret_in_source`：`sourcesContent` 中含硬编码密钥/令牌模式（如 `AKIA[0-9A-Z]{16}`、`sk_live_[A-Za-z0-9]{12,}`、`BEGIN PRIVATE KEY`、`PASSWORD\s*=\s*["'][^"']{6,}`），必须通过 VLQ 映射精确定位其在生成文件中的 `gen_line`/`gen_col`（若某行有多段映射，取距离 `orig_col` 最近的前驱映射段；无生成位置映射时 `gen_line=0, gen_col=0`）。
- `node htmlguard.mjs bench`：运行 4 MB 富文本对抗样本净化 + 4 MB SourceMap VLQ 审计基准，报告 `seconds` 与 `max_rss`。

## 净化白名单与安全规范
1. **允许标签**：`a, b, blockquote, br, code, dd, div, dl, dt, em, h1, h2, h3, h4, h5, h6, hr, i, img, li, ol, p, pre, span, strong, sub, sup, table, tbody, td, th, thead, tr, u, ul`。
2. **危险整块丢弃标签**（连同内部文本/子树一并彻底移除）：`script, style, iframe, object, embed, svg, math, template, noscript, textarea, title, xmp, form, input, button, select, meta, link, base`。其余不在白名单的标签仅剥离标签外壳保留安全文本。
3. **允许属性**：
   - 全局：`class, title, dir, lang, id`（其中 `id` 若命中浏览器敏感全局名 `window, document, location, body, forms, scripts, cookie, domain, parent, top, self, defaultView, createElement, getElementById, __proto__, prototype, constructor`（忽略大小写）必须丢弃！）。
   - `a`：`href, target, rel`；`img`：`src, alt, width, height`；`td, th`：`colspan, rowspan`；全局受控 `style`。
   - **URL 属性（`href`/`src`）**：先完整解码 HTML 实体（含命名实体、十进制/十六进制数字实体及缺分号数字实体）并去除 ASCII 控制字符（`<= 0x20`），仅允许 `http:`, `https:`, `mailto:`, `tel:` 或安全相对路径（以 `/`（非 `//`）、`./`、`../`、`#`、`?` 开头或不含 `:` 的纯相对路径），其余一律丢弃。
   - **重复属性**：同一元素上同一属性名重复出现时丢弃后续重复项，严禁后值覆盖绕过。
   - **安全 `style` 属性**：解码 CSS 反斜杠十六进制转义与注释后，按分号拆分声明，仅保留安全样式属性（`color, background-color, font-weight, font-style, text-align, text-decoration, margin, padding, border, width, height, display`）且值中不得含 `url(`, `expression`, `javascript`, `vbscript`, `@import`, `behavior`, `-moz-binding`（忽略大小写）。
   - **最大嵌套深度**：超 `64` 层的深嵌套截断展平，绝不递归爆栈。
   - **规范二次幂等**：输出必须严格转义文本中的 `& < >` 与属性值中的 `& < > " '`，且满足 `sanitize(sanitize(x)) === sanitize(x)`，且重解析零危险标签/属性。

## 指标要求
- 全部对抗 XSS 与 SourceMap VLQ 定位严格准确；
- `node htmlguard.mjs bench` 总耗时 `<= 0.60s`、峰值驻留内存 `<= 180 MiB`。
