# docshield

离线净化 OpenAPI 门户发布数据，并审计本地静态构建目录。只需要 Node.js。命令向标准输出写一行 JSON，遇到无效输入或无法读取清单时向标准错误输出诊断并退出 1。生成报告时退出 0，即使报告列出了问题。地址只做离线判断，源码映射也只读取包内本地文件。

```bash
node docshield.mjs clean examples/spec.json
node docshield.mjs audit examples/build
node docshield.mjs bench
node --test tests/test_basic.mjs
```

## 规范净化

`clean <spec.json|->` 输出 `{ok:true,spec,blocked}`。输入为 JSON 对象。`blocked` 包含 `urls`、`keys`、`samples`、`rich_text` 四个整数计数，依次对应移除的地址记录或字段、移除的键、移除的示例或参数值、发生变化的富文本字段。移除整个记录时其中的内容不重复计数。保留数组顺序与无关数据。

- 在任意 OpenAPI 层级处理 `servers` 中的每项、`externalDocs.url`、OAuth 的 `authorizationUrl`、`tokenUrl`、`refreshUrl` 及 `openIdConnectUrl`。只接受明确的公网绝对 HTTPS 地址。凭据、协议相对地址、明文、控制字符、本地及非公网主机、非公网地址的 IPv4 或 IPv6 表示，以及含 `..` 路径段的地址均移除。转义表示适用同一规则。合法地址的原始拼写保留。
- 保留服务器模板的原文和变量定义。变量名由英文字母开头，允许数字和下划线。默认值及所有枚举值只能由字母、数字、连字符、下划线组成，可用单个点连接非空段。若登记了枚举，默认值须列在其中。模板引用必须有定义，且变量只能在主机之后出现。非法服务器整项移除。
- 大小写无关地移除任意对象层级的 `__proto__`、`constructor`、`prototype`。自定义扩展只保留 `x-codeSamples`、`x-displayName`、`x-tagGroups`，其内部同样接受净化。
- 对 `x-codeSamples` 逐项处理，对 `example`、`examples` 的参数数据逐层处理。含控制字符、伪造头字段换行或命令串接、替换、管道和重定向标记的样本移除，常规代码样例可使用换行排版。等效的实体、百分号或转义换行适用同一限制。示例的 `externalValue` 也遵从公网 HTTPS 规则。程序不会执行样例。
- `description` 和 `summary`（包括回调内的说明）支持段落、强调、列表、链接、引用、预格式文本与行内代码。允许 `p strong em b i u span ul ol li br code pre a blockquote`。移除注释、声明及活动容器和内部内容。未列出的普通标签去除外壳并保留正文。事件和其他不支持的属性移除。仅保留 `title`、链接的安全 `href` 和白名单样式。样式限 `color`、`background-color`（三位或六位十六进制颜色，以及 black、white、red、green、blue、gray、grey、navy、teal、purple、orange、transparent），`font-weight`（normal、bold、100 至 900 的百位数）及 `text-decoration`（none、underline、line-through）。链接和样式属性中的数值实体与协议相关命名实体按等效字符判断。输出标签和属性名使用小写，属性使用双引号与安全转义，样式属性按输入顺序以分号连接有效声明并去掉分隔处空白。

## 构建审计

`audit <build-dir>` 从根目录读取 `portal-build.json`，以下记录使用相对于根目录的正斜杠路径，符号链接不参与审计。

```json
{
  "pages": {
    "overview": {
      "entry": {"file": "pages/overview.html", "sri": "sha384-…"},
      "examples": [{"file": "sdk/request.txt"}],
      "uses": ["portal"]
    }
  },
  "modules": [
    {"key": "portal", "file": "assets/portal.js", "critical": true, "sri": "sha512-…", "uses": []}
  ]
}
```

| 输出字段 | 契约 |
| --- | --- |
| `ok` | 报告完成时为 `true`。 |
| `orphan_assets` | `assets/`、`pages/` 与 `sdk/` 中未引用的常规文件，排除 `.map`，按字典序排列。 |
| `broken_refs` | `{entry,ref,reason}`。页面文件的 entry 为 `页面键:entry`，SDK 示例为 `页面键:example`，依赖用页面键或模块键。缺失或无效文件为 `missing_file`（缺失必填路径的 ref 为空字符串），未登记的模块依赖为 `missing_key`。按 `(entry,ref,reason)` 去重排序。 |
| `sri_failures` | `{entry,file,reason}`。现有文件的 `sha256-`、`sha384-`、`sha512-` 声明与实际 Base64 摘要不同，一律报 `mismatch`。页面入口与 `critical: true` 的模块还须有强摘要前缀（后两种），否则报 `weak_or_missing_sri`。二者可同时出现。按 `(entry,reason,file)` 去重排序。 |
| `import_cycles` | 仅含模块的所有简单有向依赖环，以字典序最小的键开头，末尾重复该键，按序列字典序排序。自环记为两个相同的键。 |
| `secret_findings` | `{gen_file,gen_line,gen_col,orig_source,orig_line,orig_col,kind}`。坐标从一开始，列使用 UTF-16 单元。只输出位置与类型。按 `(gen_file,gen_line,gen_col,kind,orig_source,orig_line,orig_col)` 去重排序。 |

### 凭据定位

对清单引用的 JavaScript 以及 `assets/` 下的 JavaScript 读取最后一条 `sourceMappingURL` 注释。支持带查询串或片段的包内外链、普通或声明 UTF-8 字符集的 Base64 内联，以及包含内嵌映射或包内子映射链接的 v3 分段映射。无有效映射的文件可继续正常审计其他字段。相对源码名按各自映射段的 `sourceRoot` 拼接。

- 生成文件中的匹配项以凭据起始坐标报告。源位置取同一生成行中不超过该列的最靠后映射点。未映射的区间不产生报告。
- `sourcesContent` 中仅见于原稿的匹配项，以同一原稿行上不超过该列的最靠后原稿映射点报告。多个生成点对应同一个原稿点时取最早的生成点。如果生成文件中已报告同一原稿行的相同字面值，原稿匹配项无需重复报告。
- 识别 `doc_demo_` 加至少十六位小写字母或数字（`portal_token`），以及常见的云访问键、服务令牌和私钥标记（`aws_key`、`github_token`、`stripe_key`、`private_key`）。发布样例全部采用合成值。

映射格式参考 [ECMA-426](https://tc39.es/ecma426/2024/)。

## 基准

`bench` 净化 2400 个接口操作，再审计 96 个本地模块，输出 `{ok,operations,modules,blocked_urls,findings,elapsed_sec}`。完整负载应拦截 2400 条地址并报告 12 项凭据位置，临时构建目录在命令结束时清除。整个进程耗时须不超过 0.45 秒，峰值驻留内存须不超过 180 MiB。
