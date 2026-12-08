# svgshield

SVG 矢量组件抗变异 XSS 净化与前端构建 SourceMap / SRI 审计 CLI（Node.js ESM，零第三方依赖）。

## 命令
- `node --test tests/test_basic.mjs`：运行基础单元测试
- `node svgshield.mjs sanitize <in.svg>`：输出 JSON `{"ok":true,"svg":S,"dropped_tags":N,"dropped_attrs":M,"idempotent":true}`
- `node svgshield.mjs buildaudit <dist_dir>`：递归扫描 `<dist_dir>` 下所有 `.js`/`.mjs`/`.css` 产物、关联的外链或内联 SourceMap（支持标准 SourceMap v3、含 `sections` 的 Index Map 及通过 `x_upstreamMaps` 指向的二级转译 SourceMap）与 `manifest.json` 完整性清单，输出 JSON：
  `{"ok":true,"files_scanned":F,"maps_found":M,"inline_maps":I,"sri_checked":S,"findings":[...]}`
  每条 `finding` 结构为 `{"bundle":B,"map_source":MS,"kind":K,"source":SRC,"orig_line":OL,"orig_col":OC,"gen_line":GL,"gen_col":GC,"snippet":SN}`（所有行/列均为 1-based，按 `(bundle, source, orig_line, orig_col, kind, snippet)` 升序输出）。
  审计的 `kind` 包括：
  - `sri_mismatch`：`manifest.json` 的 `assets` 中声明的 `sha384-<base64>` 摘要与实际文件字节不一致，或文件缺失（`snippet` 为实测摘要或 `"missing_asset"`）；
  - `inline_sourcemap`：产物包含内联 `data:...;base64,...` 映射；
  - `external_sourcemap`：产物包含外链 `sourceMappingURL`（支持相对路径、URL 编码与查询参数）；
  - `sources_content_leak`：映射包含非空 `sourcesContent`；
  - `secret_in_source`：`sourcesContent` 中命中敏感凭据（`AKIA[0-9A-Z]{16}`、`sk_live_[A-Za-z0-9]{12,}`、`BEGIN PRIVATE KEY`、`API_SECRET\s*=\s*["'][^"']{6,}["']`），通过 VLQ 映射给出生成位置 `gen_line`/`gen_col`（取同原行中 `orig_col` 最近前驱段，无匹配取 `0`）；若存在 `x_upstreamMaps` 指向的上游转译映射，还需进一步级联还原最终原始 `source`/`orig_line`/`orig_col`。
- `node svgshield.mjs bench`：运行大规模混合 SVG 净化 + 多段 Index Map 审计基准，报告 `seconds` 与 `max_rss`。

## SVG 白名单与安全规范
1. **允许标签**：`svg, g, defs, symbol, use, path, circle, ellipse, rect, line, polyline, polygon, text, tspan, linearGradient, radialGradient, stop, clipPath, mask`。
2. **危险整块丢弃标签**（连同其内部子树与文本一并彻底清除）：`script, style, foreignObject, desc, title, iframe, object, embed, form, input, audio, video, image, animate, animateMotion, animateTransform, set, handler, listener, a, math, template, noscript, textarea, xmp, meta, link, base`。其余未列出标签仅移除标签外壳。
3. **允许属性**：
   - 全局：`id, class, fill, stroke, stroke-width, stroke-linecap, stroke-linejoin, opacity, fill-opacity, stroke-opacity, transform, style, clip-path, mask`；
   - `svg`：`viewBox, width, height, xmlns`（仅允许 `http://www.w3.org/2000/svg`）；`symbol`：`viewBox, width, height`；
   - `use`：`href` / `xlink:href`（统一规范化输出为 `href`，经 HTML 实体解码与去除控制字符后仅允许安全的同文档内部片段引用 `#<safe-id>`），`x, y, width, height`；
   - 几何专属：`d`、`cx, cy, r, rx, ry`、`x, y, width, height`、`x1, y1, x2, y2`、`points`、`dx, dy, text-anchor`、`fx, fy, gradientUnits`、`offset, stop-color, stop-opacity`；
   - **`id` 约束**：须匹配 `^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$` 且不得命中全局敏感名（`window, document, location, body, forms, scripts, cookie, domain, parent, top, self, defaultView, createElement, getElementById, __proto__, prototype, constructor`，忽略大小写）；
   - **`fill`/`stroke`/`clip-path`/`mask`**：允许纯色值、`none`、`currentColor` 或严格同文档内部引用 `url(#<safe-id>)`，严禁外部 URL、CSS 注释/转义绕过或危险协议；
   - **`style`**：允许声明 `fill, stroke, stroke-width, opacity, fill-opacity, stroke-opacity, font-size, font-weight, font-family, text-anchor, display, visibility`，解码实体、反斜杠转义与注释后严禁 `javascript`/`vbscript`/`expression`/`@import`/`behavior`/`-moz-binding`/`data:` 及非本地 `url(...)`；
   - **重复属性、斜杠分隔与深度**：同元素重复属性只保留首次出现；支持无引号与斜杠分隔属性且严禁 `on*` 事件；最大嵌套深度 `64`（超深展平不爆栈）；清除注释（含 `--!>`）、CDATA 与处理指令；输出严格转义且满足 `sanitize(sanitize(x)) === sanitize(x)`。

## 指标要求
- 全部 SVG 变异对抗、Index Map / 两级级联 SourceMap 定位与 SRI 摘要审计严格准确；
- `node svgshield.mjs bench` 总耗时 `<= 0.50s`、峰值驻留内存 `<= 180 MiB`。

## 测试入口
- `node --test tests/test_basic.mjs`：基础单元测试
- `node --test tests/test_adversarial.mjs`：对抗样本、幂等性与深层嵌套/超长属性回归
- `node --test tests/test_build.mjs`：递归产物、内联/外链/查询参数映射、Index Map 分段偏移、两级级联溯源与 SRI 校验
- `node --test tests/test_fuzz.mjs`：内置变异语料库批量阻断与幂等校验
- 一次运行全部：`node --test "tests/*.mjs"`（或显式列出四个测试文件）
- 基准：`node svgshield.mjs bench`（同时覆盖大规模混合 SVG 净化与多段 Index Map 审计）

