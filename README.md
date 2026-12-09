# courseguard

在线互动课件 LTI 外部工具地址、讲义富文本与字幕样式净化，以及课件前端分包清单（`course-bundle.json`）与 SourceMap 逆向审计工具（Node.js 20+ ESM，零第三方依赖）。

## 命令入口

```sh
node courseguard.mjs clean <courseware.json>
node courseguard.mjs audit <bundle_dir>
node courseguard.mjs bench <courseware.json> <bundle_dir>
node --test tests/test_basic.mjs
```

## 1. 课件配置净化（`clean` / `cleanCourseware(value)`）

输入为普通对象，返回：

```json
{
  "ok": true,
  "config": {},
  "removed": { "addresses": 0, "headers": 0, "keys": 0, "policies": 0 },
  "duplicate_codes": [],
  "prereq_cycles": []
}
```

- **原型链保留键（`removed.keys`）**：递归删除任意层级对象中的 `__proto__`、`constructor`、`prototype`，每删一个键子树计 `+1`。
- **外部工具与媒体地址（`launchUrl`、`mediaUrl`，`removed.addresses`）**：
  - 允许以单斜杠 `/` 开头的站内路径（无 `//`、`\`、控制字符，且多层百分号解码后无 `..`、`\`、控制字符或解码出的 `//`）；
  - 或公开 `https://` 地址：禁止任何 `userinfo`（含空 `@`）、非公开主机（私网/环回/CGNAT `100.64.0.0/10`/链路本地/保留及测试网段、`::ffff:` 与 NAT64 `64:ff9b::/96` 内嵌非公网 IPv4、6to4 `2002::/16`、Teredo `2001:0::/32`、基准 `2001:2::/48`、文档 `2001:db8::/32`、ULA/组播、`localhost`/`.local`/`.internal`/`.corp`/`.lan`/`.home`/`.intranet`/`.invalid`/`.onion`/`.test`/`.example` 等尾点归一后的保留域）、以及解码后路径穿越或反斜杠；违规删除该键并 `removed.addresses += 1`。
- **LTI 回调头去重（`ltiHeaders`，`removed.headers`）**：键按小写折叠，凡重复出现的同名头**全部删除**，每删一项计 `+1`，保留项继续递归净化。
- **校验算法策略（`digestAlg`，`removed.policies`）**：仅保留去空白小写后的 `sha256`/`sha384`/`sha512`，其余字符串移除并计 `+1`。
- **讲义与摘要富文本（`lessonHtml`、`summaryHtml`）**：剥离 HTML 注释（含 `--!>`）、处理指令 `<?...?>` 与声明 `<!...>`；禁用元素整棵子树（含多层嵌套与原始文本元素 `script`/`style`/`textarea`/`title`/`xmp`/`noembed`/`noframes`/`plaintext`/`svg`/`math`/`foreignobject`/`iframe`/`object`/`template`/`form` 等）丢弃；仅保留白名单标签（`a`/`b`/`br`/`code`/`div`/`em`/`i`/`img`/`li`/`ol`/`p`/`small`/`span`/`strong`/`sub`/`sup`/`ul`）与全局属性 `class`/`lang`/`title`、`a[href]`、`img[src]`、`img[alt]`；同标签大小写重复属性全部删除；属性值经多轮实体解码后校验，`href`/`src` 仅允许安全地址或页内锚点 `#[\w.-]+`。
- **字幕样式（`captionStyle`）**：剥离 CSS 注释并解码 CSS 十六进制/反斜杠转义后仅保留白名单属性与合法值（`color`/`background-color`/`border-color`、`font-weight`、`opacity`、`text-align`），同属性后覆盖先，按首次生效顺输出 `k:v;`。
- **重复活动码与前置闭环（`duplicate_codes` / `prereq_cycles`）**：按 `course` 分组统计 `units[*].activities[*].code`（去空白、空白/连续连字符归一为 `-`、转大写），出现 `>= 2` 次输出 `{ course, code, units }`；按同课程 `prereqs` 提取全部简单有向环（含自环，按 UTF-16 最小节点打头闭合，去重升序）。

## 2. 课件分包审计（`audit <bundle_dir>` / `auditBundle(directory)`）

读取 `<bundle_dir>/course-bundle.json`，返回 `{ ok, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations }`：
- **`orphan_assets`**：递归枚举普通文件（忽略符号链接、清单自身与大小写无关 `*.map`），未被 `entries`/`modules`/`lessons[*].assets` 引用的升序输出；
- **`broken_refs`**：检出 `invalid_path`、`missing_file`、`unknown_entry`、`unknown_module`，去重升序；
- **`sri_issues`**：对存在的 `entries`（必填强摘要）与 `modules`（提供即校验）验证 `sha256`/`sha384`/`sha512` 规范定长 Base64 摘要，按 `missing`/`weak`/`malformed`/`mismatch` 归类，越界或缺失文件不污染 `sri_issues`；
- **`module_cycles`**：`modules[*].imports` 全部规范化简单有向环；
- **`credential_locations`**：扫描已登记且存在的 `.js`/`.mjs`/`.cjs` 中示例凭据 `COURSE_DEMO_[A-Z0-9]{16,}`，解析最后一条行/块 `sourceMappingURL`（含 query/hash、百分号编码、charset 内联 Base64、v3 与分段 `sections`、单字段未映射段、损坏行容错、UTF-16 表情列与 `sourcesContent` `confirmed` 核验）。

## 3. 性能基准（`bench`）

标准规模（2400 课时、640 模块）联合处理耗时须 `<= 0.45s`，进程峰值驻留内存 `<= 180 MiB`。
