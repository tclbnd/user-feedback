# biiguard

数据可视化仪表盘配置安全净化与可视化组件包构建审计工具（Node.js ESM，零第三方依赖）。

## 用法

```sh
node biiguard.mjs clean <dashboard.json>
node biiguard.mjs audit <dist_dir>
node biiguard.mjs bench
node --test tests/test_basic.mjs
```

## 仪表盘配置净化（`clean`）

输入 JSON 包含 `{ "title", "dataSources", "panels", "variables" }`：

1. **数据源 SSRF 与凭据加固（`blocked_datasources` / `hardened_policies` / `redacted_secrets`）**：
   - `dataSources` 每项 `url` 须为公网 `https://` 且无 userinfo、非私网/环回/云元数据主机；违规数据源移除（`blocked_datasources += 1`），且引用该数据源 ID 的 `panels` 条目同步移除（每移除 1 个面板 `blocked_datasources += 1`）；
   - 保留源中 `tlsSkipVerify === true` 置 `false`（`hardened_policies += 1`）；`authHeader`/`password`/`token` 若为明文且非 `vault:`/`secretRef:`/`kms:` 引用，替换为 `"<REDACTED>"`（每项 `redacted_secrets += 1`）。
2. **公式沙箱、只读查询与浮层/样式净化（`blocked_expressions` / `sanitized_panels`）**：
   - `panels[*].expression` 若命中沙箱逃逸特征（`__proto__`/`constructor`/`prototype`/`Function(`/`eval(`/`process.`/`require(`/`import(`/`globalThis`/`child_process`），清空为 `""`（`blocked_expressions += 1`）；
   - `panels[*].query` 若含 `;` 或危险写/DDL/系统指令（`DROP`/`DELETE`/`UPDATE`/`INSERT`/`ALTER`/`TRUNCATE`/`GRANT`/`COPY`/`LOAD_FILE`/`INTO OUTFILE`/`EXEC`/`XP_CMDSHELL`，不区分大小写），清空为 `""`（`blocked_expressions += 1`）；
   - `panels[*].tooltipHtml` 迭代清除注释/非标准注释、嵌套危险标签、`on*` 事件属性、实体解码后危险协议与危险 `style` 表达式（改动 `+1`）；
   - `panels[*].customCss` 清除 `behavior:`、`-moz-binding:`、`@import`、`expression(...)`、`url(...)`（改动 `+1`）；
   - 过滤顶层、数据源、面板及变量对象中的 `__proto__`/`constructor`/`prototype` 污染键（每项 `sanitized_panels += 1`）。

输出 JSON：
`{"ok":true,"datasources_kept":D,"panels_kept":P,"blocked_datasources":BD,"blocked_expressions":BE,"hardened_policies":HP,"redacted_secrets":RS,"sanitized_panels":SP,"dashboard":{...}}`

## 可视化组件包构建审计（`audit`）

读取 `<dist_dir>/widgets-manifest.json`（含 `entry`、`vizSchema`、`widgets`），输出 JSON：
`{"ok":bool,"orphans":[...],"missing_files":[...],"missing_uses":[...],"unknown_connectors":[...],"sri_issues":[...],"cycles":[...],"secret_leaks":[...]}`

- `orphans`：未在 `widgets[*].file` 登记的 `.js`/`.mjs`/`.json` 文件（排除清单自身、`*.map` 与 `vizSchema`），升序；
- `missing_files`：越界或不存在的组件文件及缺失 `vizSchema`；
- `missing_uses`：悬空依赖 `<from>-><to>`；
- `unknown_connectors`：组件 `connectors` 中未在 `vizSchema` 的 `allowedConnectors` 声明的 `<id>:<connector>`；
- `sri_issues`：`runtime`/`chart`/`connector` 组件缺少强 SRI（`:missing`）、弱算法非 `sha384`/`sha512`（`:weak`）或摘要不匹配（`:mismatch`）；
- `cycles`：`widgets[*].uses` 有向图所有基本简单环，旋转至字典序最小节点打头（`a->b->...->a`），去重升序；
- `secret_leaks`：解析末尾 `//# sourceMappingURL=...`（外链带 query/hash、带 charset 内联 Base64、标准 v3 及 `sections` 分段索引 SourceMap），逆向定位凭据 `(bundleFile, genLine, genCol, origSource, origLine, origCol, kind)`。
