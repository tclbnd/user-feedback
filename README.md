# oidcshield

多租户客户端注册、授权回执和登录同意页的离线净化工具，同时生成前端鉴权 SDK 的发布审计报告。Node.js 命令输出单个 JSON 对象。

```bash
node oidcshield.mjs clean <registration.ndjson>
node oidcshield.mjs audit <release_dir>
node oidcshield.mjs bench
node --test tests/test_basic.mjs
```

## 注册流水与回执

每行是一个 JSON 对象，忽略空行。两种记录通过 `record` 区分。

```jsonl
{"record":"registration","tenant":"lumen","client_id":"portal","metadata":{"issuer":"https://accounts.tenant.example/research","redirect_uris":["https://portal.tenant.example/complete"],"response_types":["code"],"grant_types":["authorization_code"],"require_pkce":true,"pkce_method":"S256","id_token_signed_response_alg":"PS256"},"consent":"<p>同意授权</p>"}
{"record":"callback","tenant":"lumen","client_id":"portal","request_id":"return-1","phase":"login","redirect_uri":"https://portal.tenant.example/complete","issuer":"https://accounts.tenant.example/research","state":"flow_observation_001","expected_state":"flow_observation_001"}
```

- `tenant`、`client_id`、`request_id` 以字母或数字开头，后续允许字母、数字、下划线、点和连字符，长度最多 96。注册按租户与客户端组合键关联，输出保留首次出现顺序，存在重复注册的组合禁用。任意对象层级的原型相关保留键都要移除。
- `issuer`、可选的 `jwks_uri` 及登录和退出回调列表必须是明确的公网 HTTPS 地址，不允许片段、路径越界或通配注册。保留原始地址文本，回调列表按输入次序去重。
- `response_types` 只保留 `code`，`grant_types` 只保留 `authorization_code` 与 `refresh_token`，并保证前者存在。强制 `require_pkce: true` 和 `pkce_method: "S256"`。签名保留 `RS256/384/512`、`PS256/384/512`、`ES256/384/512`、`EdDSA`，其余统一采用 `RS256`。缺失或未知的 `client_type` 按公开客户端处理。
- 机密客户端的 `client_secret` 至少包含 32 位可见 ASCII 字符。长度或字符不合规时移除密钥并禁用注册，合规时输出 `"***REDACTED***"`。公开客户端移除任何密钥字段。缺失合法颁发者、登录回调或授权码响应的注册同样禁用。
- 登录和退出回执使用 `phase` 对应的回调列表，要求地址原文和颁发者与有效注册完全一致。`state` 由 16 至 128 位字母、数字、下划线或连字符组成，必须与流水记录中的 `expected_state` 相符。同一租户、客户端、阶段与状态组合只接受一次，接受的回执保留原顺序，仅回显 `request_id`、`tenant`、`client_id`、`phase`、`redirect_uri`。这份流水的 `expected_state` 是上游提供的会话记录。
- `consent` 支持 `p strong em b i u span ul ol li br code a`，保留普通 `title`、安全公网 HTTPS 链接与静态样式。静态样式包括颜色、背景颜色、字重和下划线或删除线。去除活跃容器及其内容、注释、指令和不安全属性或样式。

输出字段为 `ok: true` 和 `config: {registrations, accepted_callbacks}`。注册含 `tenant`、`client_id`、`enabled`、`metadata` 和可选的 `consent`。
`blocked_endpoint` 按被删地址计数，缺少颁发者也计一次。 `blocked_policy` 按被拒绝策略项或发生强制纠偏的字段计数，重复或身份无效的注册亦计一次。 `blocked_callback` 按被拒回执计数。 `blocked_key` 按被移除的键计数。 `blocked_markup` 按被移除的容器、其他不支持的开始标签、注释、指令、属性及样式声明计数，移除容器时内部不重复计数。
`registration_violations` 汇总诊断标识，按字典序去重；注册项格式为 `租户/客户端:字段`，回执项为 `请求标识:rejected`。

## SDK 发布清册

包根目录的 `sdk-release.ndjson` 每行登记一个运行目标或一个组件。目标的产物和类型清单都必须存在，组件可通过 `requires` 引用其他组件。类型清单本身以包内文件参与对账。

```jsonl
{"record":"target","label":"browser","artifact":"browser/index.mjs","declarations":"metadata/browser.json","digest":"sha512-…","requires":["redirect"]}
{"record":"piece","label":"redirect","artifact":"browser/redirect.mjs","tier":"bootstrap","digest":"sha384-…","requires":[]}
```

| 输出字段 | 契约 |
| --- | --- |
| `ok` | 成功生成报告时为 `true`，发现项由下列数组表达 |
| `orphan_assets` | `browser/`、`worker/`、`metadata/` 下未登记的脚本、页面、样式、数据与 WebAssembly 资产，按相对路径字典序排列，不含映射文件 |
| `broken_refs` | `{entry, ref, reason}`。目标文件用 `target:<label>`，类型清单用 `metadata:<label>`，组件用 `label`。缺少包内常规文件或路径，记 `missing_file`；未知组件键记 `missing_key`。缺失的必填路径用空字符串占位。按 `(entry, ref, reason)` 去重排序 |
| `sri_failures` | `{entry, file, reason}`。文件存在且声明了受支持的摘要前缀（`sha256-`、`sha384-`、`sha512-`），摘要不符记 `mismatch`。运行目标与 `tier: "bootstrap"` 的组件要求合法的 `sha384-` 或 `sha512-`，不符时另记 `weak_or_missing_sri`。按 `(entry, reason, file)` 去重排序 |
| `import_cycles` | 组件依赖的全部简单有向环，每个从字典序最小键开始并闭合，按键逐项字典序排列 |
| `secret_findings` | 用最后一条映射声明读取包内外链或内联的 v3 映射，支持平面及分段格式。逐张平面映射或分段子图，有映射位置的源码行以最早的生成映射点输出 `{gen_file, gen_line, gen_col, orig_source, orig_line, kind}`。原文件名含映射中的源码根路径，坐标从一开始。按 `(gen_file, gen_line, gen_col, kind, orig_source, orig_line)` 去重排序 |

凭据类别为 `aws_key`、`github_token`、`stripe_key`、`private_key`，以及以 `reg_demo_` 开头、后接至少 20 位小写字母或数字的测试用 `registration_secret`。结果中不回显凭据。

## 性能

`bench` 处理批量注册及回执，构建临时 SDK 目录并读取审计结果。输出 `{ok, registrations, callbacks, modules, findings, elapsed_sec}`。整个进程耗时上限为 0.45 秒，峰值驻留内存上限为 180 MiB。
