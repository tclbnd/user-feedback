# cspaudit

零依赖 W3C Content Security Policy Level 3 多策略头交集解析、请求裁决与安全绕过审计处理内核（Node.js ESM，标准库实现）。

## 运行方式

```bash
node --test tests/test_basic.mjs
node bin/cspaudit.mjs evaluate <input.json>
node bin/cspaudit.mjs bench
```

## 输入协议（`<input.json>`）

JSON 对象包含：

- `documentOrigin`：合法 `http://` 或 `https://` 文档源（如 `"https://app.example.com"` 或 `"https://app.example.com:8443"`）；
- `policies`：非空字符串数组，每项为一条 `Content-Security-Policy` 策略头（由 `;` 分隔指令，指令名大小写不敏感，后跟空白分隔的源表达式列表）；
- `requests`：资源请求对象数组，每项包含：
  - `id`：非空字符串标识；
  - `kind`：取值为 `"script"`、`"script-elem"`、`"style"`、`"style-elem"`、`"img"`、`"connect"`、`"font"`、`"frame"`、`"worker"`、`"object"`、`"base-uri"`、`"form-action"`、`"frame-ancestors"` 之一；
  - `url`（可选字符串）：外部资源 URL；
  - `inline`（可选布尔值，默认 `false`）：是否为内联脚本或样式；
  - `content`（可选字符串）：内联或脚本原始内容，用于 `'sha256-...'` / `'sha384-...'`（Base64 摘要）校验；
  - `nonce`（可选字符串）：元素的 nonce 属性值；
  - `parserInserted`（可选布尔值，默认 `true`）：脚本是否由 HTML 解析器直接插入；
  - `createdByTrusted`（可选布尔值，默认 `false`）：脚本是否由已通过 CSP 信任的脚本动态创建。

## 核心规范语义

1. **策略解析与重复指令首条生效**：
   - 每条策略按 `;` 拆分，忽略空白片段；指令名转小写；**同一条策略内若重复出现同名指令，仅保留首次声明并忽略后续重复指令**；
   - 多条策略取严格交集：一个请求必须同时被 `policies` 中**每一条策略**允许，最终才判为 `allowed: true`；任意一条拒绝则 `allowed: false`，并记录触发拦截的策略下标与生效指令名。
2. **指令回退树**：
   - `script-elem`: `script-src-elem` -> `script-src` -> `default-src`；
   - `script`: `script-src` -> `default-src`；
   - `style-elem`: `style-src-elem` -> `style-src` -> `default-src`；
   - `style`: `style-src` -> `default-src`；
   - `worker`: `worker-src` -> `child-src` -> `script-src` -> `default-src`；
   - `frame`: `frame-src` -> `child-src` -> `default-src`；
   - `img` / `connect` / `font` / `object`: 对应 `*-src` -> `default-src`；
   - **非 fetch 指令绝不回退 `default-src`**：`base-uri`、`form-action`、`frame-ancestors` 仅查自身指令，未声明时默认放行（`effectiveDirective: null`）。
3. **Nonce / Hash / `'unsafe-inline'` / `'strict-dynamic'` 规则**：
   - 对内联请求（`inline === true`，仅适用于脚本与样式类）：
     - 若生效源列表存在任意 `'nonce-<val>'` 或 `'sha256-<b64>'` / `'sha384-<b64>'` 或 `'strict-dynamic'`，则同源列表中的 `'unsafe-inline'` **自动失效**；
     - 存在匹配请求的 `nonce`（非空精确相等）或匹配 `content` 的标准 Base64 SHA-256/SHA-384 摘要时允许；否则仅当不含 nonce/hash/`'strict-dynamic'` 且存在 `'unsafe-inline'` 时允许。
   - 对外部脚本请求（`kind` 为 `script` 或 `script-elem` 且 `inline !== true`）：
     - 若生效源列表含 `'strict-dynamic'`：
       - 忽略列表中的主机源、`'self'` 与 scheme 源（如 `https:`）；
       - 若请求的 `nonce` 或 `content` 摘要匹配列表中任一 nonce/hash 源，允许；
       - 否则仅当 `parserInserted === false && createdByTrusted === true` 时允许；其余一律拒绝。
     - 若不含 `'strict-dynamic'`：先检查 nonce/hash 匹配，否则按源表达式列表匹配 `url`。
4. **源表达式匹配规则**：
   - `'none'`：若列表仅含 `'none'`（或无其它可匹配项）则拒绝一切；
   - `'self'`：与 `documentOrigin` 的协议（小写）、主机（小写）与有效端口（`http` 默认 `80`，`https` 默认 `443`）全部一致；
   - scheme 源（如 `https:`、`data:`、`blob:`）：匹配 URL 协议；
   - host 源（可选 `scheme://`，`host` 支持前导 `*.` 通配符或 `*`，可选 `:port` 或 `:*`，可选 `/path`）：
     - 无显式 scheme 时，仅匹配与 `documentOrigin` 相同协议（或 `http` 升级至 `https` 时要求显式指定或同协议：严格要求无 scheme 时协议与 `documentOrigin` 相同，或 `documentOrigin` 为 `http` 时亦允许 `https`）；
     - `*.example.com` 仅匹配 `example.com` 的严格子域名（如 `a.example.com`、`x.y.example.com`），**绝不匹配裸域 `example.com`**；
     - 端口未指定时按协议默认端口匹配（`http:80`, `https:443`），`:*` 匹配任意有效端口；
     - 路径以 `/` 结尾时按目录前缀匹配（如 `/static/` 匹配 `/static/app.js`，不匹配 `/static2/app.js`）；不以 `/` 结尾时按精确路径匹配（如 `/js/a.js` 仅匹配 `/js/a.js`）。
5. **高危绕过审计（`audit`）**：
   - 汇总全部策略最终交集风险标记（字典序去重）：
     - `MISSING_OBJECT_SRC`：没有任何策略显式或经 `default-src` 将 `object-src` 收紧为 `'none'`；
     - `MISSING_BASE_URI`：没有任何策略声明 `base-uri`；
     - `UNSAFE_INLINE_SCRIPT`：存在某条策略的生效脚本指令允许裸 `'unsafe-inline'`（即未同时包含 nonce/hash/`'strict-dynamic'`）；
     - `WILDCARD_SCRIPT_HOST`：存在某条策略未启用 `'strict-dynamic'` 且生效脚本指令包含 `*`、`http:`、`https:` 或 `data:` 过宽源。

## 输出与错误协议

- `evaluate` 输出单行 JSON：`{"op":"evaluate","ok":true,"policy_count":P,"results":[{"id":"...","allowed":true|false,"blocked_by":null|{"policy_index":i,"directive":"..."}}],"audit":[...],"checksum":"<16hex>"}`；
- 缺失文件、非法 JSON、非法 `documentOrigin`、空 `policies`、非法请求 `kind` 或非法参数均退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。

## 性能基准（`node bin/cspaudit.mjs bench`）

执行 500 组多头复合策略与 5000 次涵盖回退链、`strict-dynamic`、重复指令、通配域、默认端口与路径对抗的请求裁决，输出单行 JSON：

```json
{"op":"bench","ok":true,"policies":500,"decisions":5000,"allowed":...,"blocked":...,"invariants_ok":true,"checksum":"...","seconds":0.06,"peak_rss_bytes":65000000}
```

要求 `ok == true`、`decisions == 5000`、`invariants_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 128 MiB`。
