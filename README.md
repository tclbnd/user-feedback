# 医疗影像访问与阅片发布核查

`medguard.mjs` 用于净化会诊共享设置和病历批注，并审核待发布的阅片插件。运行环境为 Node.js 20 或以上，命令将 JSON 报告写到标准输出。输入读取失败时以非零状态退出。

```sh
node medguard.mjs clean examples/study-access.json
node medguard.mjs audit examples/viewer-release
node medguard.mjs bench examples/study-access.json examples/viewer-release
node --test tests/test_basic.mjs
```

## 影像检查配置

配置对象包含 `studies` 数组。每份检查使用 `studyId`、`hospital` 和 `studyCode` 标识。净化结果包括 `ok`、`config`、`removed`、`duplicate_study_codes` 和 `workflow_cycles`。删除计数包含 `addresses`、`modalities`、`policies`、`headers` 和 `keys` 五项。合法值和无关业务数据应保留，输入文件保持原样。

- `dicomEndpointUrl` 只接受公网 HTTPS 绝对地址。`shareUrl`、`viewerUrl` 另外接受单个斜杠开头的安全站内路径。拒绝协议相对地址、嵌入凭据、内部 DNS 名称、私有、回环、保留、链路本地和 CGNAT 地址，以及非标准点分十进制 IPv4。对 IPv4 映射 IPv6、NAT64 `64:ff9b::/96`、6to4 和 Teredo 同时核查其中携带的 IPv4 地址。拒绝未指定 IPv6 地址，以及路径中的控制字符、零宽字符、反斜杠、双斜杠和单点及双点段，覆盖多层编码形式。错误地址整字段移除，记入 `addresses`。地址规则用于离线配置检查，以主机名和 IP 字面量为准。
- `allowedModalities` 的元素去首尾空白并转大写，只留 `CT`、`MR`、`US`、`CR`、`DX`、`PT`，按首次出现顺序去重。每个非法元素记入 `modalities`，重复的合法值仅去重。非数组字段变为空数组并记一次。
- `auditSigAlg` 去首尾空白并转小写，只接受 `ed25519`、`es384`、`rs256`。其他值整字段移除，记入 `policies`。
- 递归删除 `__proto__`、`constructor` 和 `prototype`，每个被删除的键记入 `keys`。`clinicHeaders` 的保留键大小写无关，包括这三个键以及 `host`、`content-length`、`transfer-encoding`、`connection`、`cookie`、`authorization`、`proxy-authorization`、`set-cookie`、`te`、`trailer`、`upgrade`、`keep-alive`、`forwarded`、`proxy-connection`，一并记入 `keys`。其余头名必须为有效 HTTP token，忽略大小写出现重名时整组剔除。非法头名、非字符串值及含 CR、LF、NUL 的头逐条计入 `headers`。非对象头字段变为空对象并记一次。
- `annotationHtml` 和 `disclaimerHtml` 保留常用段落、标题、列表、表格、强调、链接及图片。保留安全的 `class`、`title`、`lang`、`aria-label`，以及链接的安全 `href` 和图片的安全 `src`、`alt`。安全链接包括 `#series-2` 一类片段标识。多层实体包裹的危险子树、注释、声明、事件属性和行内样式都应清除。
- `viewerCss` 保留安全的文字、颜色、边框、间距、不透明度和尺寸声明，拒绝可加载外部资源、执行表达式及引入外部样式的内容。HTML 实体、CSS 注释及十六进制转义均应纳入判定。保留声明按输入顺序，以 `; ` 分隔。三个批注或样式字段接受字符串，其他类型变为空字符串。

同院核查使用去除首尾空白后的 `hospital`。检查编号使用 Unicode NFKC、首尾去空白、大写，以及空白和连字符序列统一为单个连字符。重复编号项形如 `{ hospital, studyCode, studyIds }`，检查 ID 排序去重。`workflowRequires` 是同院先决检查 ID 数组，生成 `{ hospital, cycle }`。未知或外院节点不参与。报告包含每个不同的有向简单环（含自环），循环开头和结尾为字典序最小的节点。编号和环均按医院及各自内容升序输出。

## 阅片插件发布目录

发布根目录包含 `viewer-plugin-manifest.json`，顶层 `plugins` 对象以阅片插件标识为键。每项可提供 `bundlePath`（分片路径）、`bundleIntegrity`（SRI）、`viewerAssets`（资产路径列表）及 `loadsPlugins`（所依赖插件标识列表）。路径以发布目录为根，以 `/` 分隔。目录包含的符号链接不可作为发布文件或映射文件。命令返回 `ok` 和以下五项。

| 项目 | 判定和输出 |
| --- | --- |
| `broken_refs` | 缺失或越界的显式分片及资源，按 `{ plugin, path }` 去重、排序。缺失分片仅记断链。 |
| `sri_issues` | 对现存分片校验文件原字节及标准 Base64 的 32/48/64 字节 `sha256` / `sha384` / `sha512` 摘要。出现多个强算法时取最强算法的摘要候选。项为 `{ plugin, path, reason }`，理由为 `missing`、`weak_algorithm`、`malformed` 或 `mismatch`。 |
| `orphan_assets` | 递归列出清单未引用的文件，排除清单本身及扩展名为 `.map` 的文件，按路径排序。 |
| `module_cycles` | 插件之间的有向简单环，与工作流使用相同的环规范化规则。 |
| `credential_locations` | 对清单引用的脚本（`.js`、`.mjs`、`.cjs`）扫描 `/\bMED_SECRET_[A-Z\d]{16,}\b/g`。按分片路径和生成位置排序，每个命中报告分片和行列。 |

SRI 算法优先级见 [W3C Subresource Integrity](https://www.w3.org/TR/sri/)。

凭据位置为 `{ bundlePath, generated_line, generated_column, source, source_line, source_column, confirmed }`。行列从 1 开始，列按 UTF-16 code unit 计。使用脚本末次 `sourceMappingURL` 所指的发布内外链映射，或内联的 JSON Base64 映射，接受附带 `charset` 的 data URI。按 SourceMap v3 的位移语义处理跨行和负 VLQ、普通映射及分级 `sections`，以当前生成行中最近且不超过命中列的段为准。相对原始源名以映射位置及 `sourceRoot` 为基准。坏行的映射丢弃并保留上一有效行的跨行状态。遇到无映射段、损坏映射或索引循环应仍返回生成位置，原始坐标为空。仅当 `sourcesContent` 在原始坐标上包含完整相同凭据时，`confirmed` 才为真。报告只列位置及确认状态。[ECMA-426 Source Map 格式](https://tc39.es/ecma426/2024/)

## 性能

`bench` 顺序完成读取配置、净化、拓扑核查和发布审计，返回 `studies`、`removed`、各报告数组的长度（凭据项简记为 `credentials`）、`seconds` 及 `rss_bytes`。完整基准含 4000 份检查配置及 40 个插件分片，端到端耗时上限 0.35 秒，峰值驻留内存上限 128 MiB。
