# xmlguard

订阅源（RSS 2.0 / Atom）XML 安全净化与前端打包产物（Webpack Stats + SourceMap）安全审计命令行工具。

## 命令入口

```bash
node xmlguard.mjs sanitize <feed.xml>
node xmlguard.mjs bundleaudit <dist_dir>
node xmlguard.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `sanitize <feed.xml>`

解析 RSS (`<item>`) 或 Atom (`<entry>`) 订阅文档并输出 JSON：

```json
{
  "ok": true,
  "items": [
    { "title": "...", "link": "...", "content_html": "..." }
  ],
  "blocked_xxe": 0,
  "blocked_xss": 0
}
```

- **文档层安全拦截（计入 `blocked_xxe`）**：
  - 禁止任意 `<!DOCTYPE ...>`、内部/外部 `<!ENTITY ...>`（含 `SYSTEM`/`PUBLIC`/参数实体 `%name;` 与嵌套实体放大）；遇到必须整块剥离且绝不展开自定义实体；
  - 除文档开头合法 XML 声明 `<?xml ...?>` 外，其余处理指令（如 `<?xml-stylesheet ...?>`、`<?php ...?>`）均须剥离并计入 `blocked_xxe`；
  - 元素嵌套深度上限 `64` 层，超出部分须截断拦截并计入 `blocked_xxe`；
  - 未被拦截的标准文本仅解码 XML 预定义五实体（`&amp;`, `&lt;`, `&gt;`, `&quot;`, `&apos;`）及合法十进制/十六进制数字字符引用，其余未知自定义实体引用（如 `&xxe;`）直接丢弃并计入 `blocked_xxe`。
- **条目提取与内嵌富文本净化（计入 `blocked_xss`）**：
  - RSS 提取 `<item>` 内的 `<title>`、`<link>`、正文优先取 `<content:encoded>` 或 `<description>`；Atom 提取 `<entry>` 内的 `<title>`、`<link href="...">`（或文本）、正文优先取 `<content>` 或 `<summary>`；
  - `<title>` 纯文本化并做 HTML 转义；
  - `<link>` 须做实体与控制字符清洗，仅允许 `https:`、`http:`、`mailto:` 或单斜杠开头的相对路径 `/...`（拒绝 `//...` 协议相对链接及 `javascript:`/`vbscript:`/`data:`/`file:`/`blob:` 等危险协议），不合法时置空 `""` 并计入 `blocked_xss`；
  - 正文字段可能包含一个或多个 `<![CDATA[...]]>` 段，或经过单重/多重实体编码的 HTML 片段；须完整拼接 CDATA 段并循环解码实体直至收敛（最多 6 轮），随后通过白名单 HTML 净化器：
    - 仅保留白名单标签：`p`, `br`, `b`, `strong`, `i`, `em`, `u`, `ul`, `ol`, `li`, `a`, `img`, `code`, `pre`, `blockquote`, `span`, `h1`-`h6`；
    - 危险容器标签（`script`, `style`, `iframe`, `object`, `embed`, `svg`, `math`, `form`, `textarea`, `noscript`, `template`, `title`, `xmp`）须连同内部文本一并移除并计入 `blocked_xss`；
    - `meta`、`base`、`link`、`input`、`button` 等危险空/交互标签移除并计入 `blocked_xss`；
    - 所有 `on*` 事件属性、`style`、`srcdoc`、`formaction` 等危险属性一律移除并计入 `blocked_xss`；
    - 同一标签出现重复属性时，若任一同名属性含危险值须拦截并拒绝放行（仅当全部安全时保留首个规范值）；
    - 白名单属性仅保留 `a` 的 `href`/`title`、`img` 的 `src`/`alt`、`code`/`pre` 的安全 `class`（仅 `[a-zA-Z0-9_- ]+`）；URL 属性遵循与 `<link>` 相同的安全协议白名单；
    - 输出中不得残留任何脚本执行标签、事件属性、危险协议或未闭合注释/CDATA 标记。

### 2. `bundleaudit <dist_dir>`

审计 `<dist_dir>` 下的 `webpack-stats.json`（若存在）以及目录下全部 `.js` / `.mjs` / `.map` 文件，输出 JSON：

```json
{
  "ok": true,
  "duplicate_modules": [
    { "module": "src/shared/date.js", "chunks": ["admin.js", "app.js"], "wasted_bytes": 1200 }
  ],
  "chunk_cycles": [
    ["a.js", "b.js", "a.js"]
  ],
  "config_leaks": [
    { "kind": "devtool", "target": "inline-source-map", "detail": "production devtool exposes source" }
  ],
  "secret_findings": [
    { "kind": "aws_key", "source": "src/auth.ts", "orig_line": 2, "gen_file": "app.js", "gen_line": 1, "gen_col": 12 }
  ]
}
```

- **重复模块归并（`duplicate_modules`）**：
  - 遍历 `webpack-stats.json` 中每个 chunk 的 `modules`（项含 `name` 与 `size`）或顶层 `modules`（项含 `name`、`size`、`chunks`）；
  - 规范化模块路径：先取最后一个 `!` 之后的路径（去掉 loader 链），去掉 `?` 之后的 query，去掉 `webpack:///` 与开头 `./`，统一为正斜杠；
  - 若同一规范模块出现在 2 个及以上去重后的 chunk 中，输出该条目（`chunks` 按字典序升序，`wasted_bytes = (chunks.length - 1) * max_size`）；列表按 `module` 字典序升序。
- **分片依赖环路（`chunk_cycles`）**：
  - 从 `webpack-stats.json` 中每个 chunk 的 `imports` 或 `children`（名称数组）构建有向图；
  - 找出全部去重后的简单有向环，每个环旋转为字典序最小的分片名开头并在末尾重复该起点（如 `["a.js", "b.js", "a.js"]`），整体按字典序排序。
- **生产配置与敏感模块审计（`config_leaks`）**：
  - 当 `mode === "production"` 且 `devtool` 不为 `false`/`null`/`""`/`"nosources-source-map"` 时，记录 `kind: "devtool"`；
  - 任意 chunk 包含禁用模块路径（匹配 `(^|/)\.env(\.|$)`、`( ^|/)(server|internal|private|__tests__|mocks?)/`、`\.test\.[jt]sx?$` 或 `^node:`）时，记录 `kind: "forbidden_module"`，`target` 为规范模块路径；
  - 产物 `.js`/`.mjs` 文本中若出现未替换的敏感环境变量访问 `process.env.(SECRET|PRIVATE|TOKEN|API_KEY|PASSWORD)[A-Z0-9_]*`，记录 `kind: "env_ref"`，`target` 为对应变量名；
  - 结果去重后按 `(kind, target)` 字典序排序。
- **源码映射凭据逆向定位（`secret_findings`）**：
  - 扫描全部 `.js` / `.mjs` 中的外链 `//# sourceMappingURL=<rel>.map` 与内联 `//# sourceMappingURL=data:application/json;base64,<b64>`，同时支持标准 SourceMap v3 与分段 Index Map（`sections`，合并各段 `offset.line` 与 `offset.column`）；
  - 检测 `sourcesContent` 中的硬编码凭据：`aws_key`（`AKIA[0-9A-Z]{16}`）、`github_token`（`ghp_[A-Za-z0-9]{20,}`）、`private_key`（`-----BEGIN [A-Z ]*PRIVATE KEY-----`）、`bearer_secret`（`sk_live_[A-Za-z0-9]{16,}`）；
  - 通过完整 Base64-VLQ 解码（含负数增量）反查命中行对应的精确 `gen_line`（1-based）与 `gen_col`（1-based，若该行存在映射取最左生成位置）；结果去重后按 `(gen_file, gen_line, gen_col, kind)` 升序。

### 3. 性能基准（`bench`）

`node xmlguard.mjs bench` 运行内置大规模订阅净化 + 分片审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
