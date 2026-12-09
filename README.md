# signguard

电子签约工作台模板字段、回调策略与批注富文本净化，以及签章前端 SDK 发布包清单与 SourceMap 逆向审计工具（Node.js 20+ ESM，零第三方依赖）。

## 命令入口

```sh
node signguard.mjs clean <templates.json>
node signguard.mjs audit <package_dir>
node signguard.mjs bench <templates.json> <package_dir>
node --test tests/test_basic.mjs
```

## 1. 模板配置净化（`clean` / `cleanTemplates(value)`）

输入为普通对象，返回：

```json
{
  "ok": true,
  "config": {},
  "removed": { "addresses": 0, "headers": 0, "keys": 0, "policies": 0 },
  "duplicate_fields": [],
  "approval_cycles": []
}
```

规则：
- **原型链保留键清洗（`removed.keys`）**：递归删除任意层级对象中的 `__proto__`、`constructor`、`prototype` 键，每删除一个保留键子树计 `+1`。
- **地址校验（`callbackUrl`、`archiveUrl`，`removed.addresses`）**：
  - 允许以单斜杠 `/` 开头的站内路径（不含 `//`、`\`、控制字符，且反复百分号解码后不含 `..`、`\`、控制字符或解码出的前导 `//`）；
  - 或公开 `https://` 地址：禁止 `userinfo`（含空 `@`）、非公开主机（环回/私网/CGNAT `100.64.0.0/10`/链路本地/保留及测试网段、`::ffff:` 与 NAT64 `64:ff9b::/96` 内嵌非公网 IPv4、6to4 `2002::/16`、Teredo `2001:0::/32`、基准 `2001:2::/48`、文档 `2001:db8::/32`、ULA/组播、`localhost`/`.local`/`.internal`/`.corp`/`.lan`/`.home`/`.intranet`/`.invalid`/`.onion`/`.test`/`.example` 等尾随点号归一后的保留域）、以及解码后路径穿越或反斜杠；
  - 合法地址原样保留；非字符串或违规条目直接删除键并 `removed.addresses += 1`。
- **回调请求头去重（`callbackHeaders`，`removed.headers`）**：将所有键按小写折叠统计出现次数；凡大小写折叠后出现次数 `> 1` 的同名头**全部移除**，每移除一个键计 `removed.headers += 1`；对保留头仍执行保留键与子对象递归清洗。
- **摘要策略（`hashAlgorithm`，`removed.policies`）**：仅接受去空白小写后为 `sha256`、`sha384`、`sha512` 的字符串，规范化为小写保留；其他字符串移除该键并 `removed.policies += 1`（非字符串字段保持不动）。
- **批注与摘要富文本净化（`annotationHtml`、`summaryHtml`）**：
  - 剥离 HTML 注释（含非标准 `--!>` 闭合）、处理指令 `<?...?>` 与声明 `<!...>`；
  - 禁用元素连同整棵子树（含内文与多层嵌套）一并丢弃：`script`、`style`、`textarea`、`title`、`xmp`、`noembed`、`noframes`、`plaintext`、`applet`、`audio`、`button`、`canvas`、`form`、`foreignobject`、`frame`、`frameset`、`iframe`、`math`、`noscript`、`object`、`select`、`svg`、`template`、`video`（孤立闭合标签一并丢弃）；
  - 仅保留白名单标签：`a`、`b`、`br`、`code`、`div`、`em`、`i`、`img`、`li`、`ol`、`p`、`small`、`span`、`strong`、`sub`、`sup`、`ul`（空元素 `br`/`img` 无闭合标签，未闭合白名单标签按栈补全，多余闭合标签丢弃）；
  - 仅保留全局属性 `class`、`lang`、`title`，以及 `a[href]`、`img[src]`、`img[alt]`；同一标签内大小写重复出现的属性全部丢弃；属性值先经多轮 HTML 实体解码后再校验与转义输出，`href`/`src` 仅允许合法地址或页内锚点 `#[\w.-]+`（不合法时仅移除该属性，保留标签外壳与文本）。
- **印章样式净化（`sealStyle`）**：剥离 CSS 注释并解码 CSS 十六进制/反斜杠转义后解析 `name:value` 声明，仅保留白名单属性与合法取值（`color`/`background-color`/`border-color` 支持 3/4/6/8 位十六进制或 `black|white|red|blue|green|gold|navy|teal|gray|transparent`；`font-weight` 支持 `normal|bold|100..900`；`opacity` 支持 `0|1|0?.\d{1,2}`；`text-align` 支持 `left|center|right|justify`），同属性后声明覆盖先声明，按首次生效顺输出 `name:value;`。
- **重复字段与审批闭环（`duplicate_fields` / `approval_cycles`）**：按 `tenant` 分组统计 `templates[*].fields[*].code`（去首尾空白、折叠连续空白与连字符为单个 `-` 并转大写），出现 `>= 2` 次记 `{ tenant, code, templates }`（`templates` 升序，同一模板多次声明保留每次；列表按 `(tenant, code)` 升序）；审批依赖 `blocks` 在同租户内构造有向图（`blocks: [b]` 视为当前模板指向 `b` 的边），提取全部简单有向环（含自环，按 UTF-16 字典序最小节点打头并在末尾闭合，跨租户合并去重后按元素升序）。

## 2. 发布包审计（`audit <package_dir>` / `auditPackage(directory)`）

读取 `<package_dir>/signing-package.json`，返回：

```json
{
  "ok": true,
  "orphan_assets": [],
  "broken_refs": [],
  "sri_issues": [],
  "module_cycles": [],
  "credential_locations": []
}
```

- **`orphan_assets`**：递归枚举普通文件（忽略符号链接、清单自身及大小写无关的 `*.map`），未被 `entries[*].file`、`modules[*].file`、`flows[*].assets[]` 引用的路径按字典序升序输出（相对包根、`/` 分隔）。
- **`broken_refs`**：检查 `entries`、`modules` 与 `flows`（`entry`、`components`、`assets`）中的非法路径（`invalid_path`：绝对路径、盘符、反斜杠、控制字符、空段、`.`/`..` 段）、缺失或非普通文件（`missing_file`，符号链接按非普通文件计）、未声明入口（`unknown_entry`）与未声明模块（`unknown_module`）。条目形如 `{ "kind", "location", "ref" }`，`location` 如 `entries.web.file`、`flows.f.assets[0]`、`modules.m.imports[1]`，按 `(kind, location, ref)` 去重升序。
- **`sri_issues`**：对磁盘上存在为普通文件的 `entries`（必填强摘要）与 `modules`（可选，提供即校验）检查 `integrity` 空白分隔令牌：`sha256`/`sha384`/`sha512` 须为规范定长 Base64 且与文件内容匹配（`malformed` / `mismatch`）；仅含 `md2`/`md5`/`sha1` 报 `weak`；必填入口无强摘要报 `missing`。条目形如 `{ "file", "kind" }`，按 `(file, kind)` 去重升序。
- **`module_cycles`**：`modules[*].imports` 有向图的全部简单有向环（含自环），规范旋转（UTF-16 字典序最小节点打头并在末尾闭合，如 `["a","b","a"]`）去重后按元素升序。
- **`credential_locations`**：扫描所有已登记且存在的 `.js`/`.mjs`/`.cjs` 脚本中的示例凭据 `SIGN_DEMO_[A-Z0-9]{16,}`，解析最后一条 `//# sourceMappingURL=...` 或 `/*# sourceMappingURL=... */`（外链带 query/hash 与百分号编码、带 charset 内联 Base64、v3 标准映射与 `sections` 分段索引映射、单字段未映射段、损坏行容错不中断），输出 `{file, line, column, source, source_line, source_column, confirmed}`（`line`/`source_line` 从 1 起、`column`/`source_column` 从 0 起；无法映射时 `source*` 为 `null`；若 `sourcesContent` 对应行列匹配该凭据正文则 `confirmed: true`），按 `(file, line, column)` 升序。

## 3. 性能基准（`bench`）

标准规模（2400 条模板、640 个模块）联合净化与审计耗时须 `<= 0.45s`，进程峰值驻留内存 `<= 180 MiB`。
