# promoshield

营销活动上线前的本地配置净化与发布包审计。需要 Node.js 20+，无第三方运行依赖。

```sh
node promoshield.mjs clean examples/sunrise.json
node promoshield.mjs audit examples/published
node --test tests/test_basic.mjs
```

命令各输出一个 JSON 对象。输入无法读取、JSON 无效、顶层形态错误或用法错误时输出 `{ "ok": false, "error": "…" }` 并退出 1。正常审计可以包含有待修正的发现，退出码仍为 0。模块也导出同步的 `cleanConfig(value)` 和 `auditRelease(directory)`。

## 配置

顶层 `activities` 是活动列表。活动的 `id` 为非空字符串，`market` 是券码及互斥关系的作用域，缺省时归入空字符串作用域。`coupons` 是含 `code` 的券项列表，码标识去掉两端空白并将英文字母转为大写后判重。重复声明按组报告一次，活动列表保留声明次数。`excludes` 是由本活动指向同作用域其他活动的单向生效约束。不存在的活动名不参与闭环。

- 在所有层级移除键名为 `__proto__`、`constructor`、`prototype` 的子树。父键子树整体移除按一个键计数。
- 在所有层级检查 `buttonUrl` 和 `posterUrl`。只能使用单斜杠起始的站内地址或指向公开主机的 `https://` 地址。协议相对形式、用户信息、反斜杠、控制字符、路径中任一层转义后的穿越段、内网及保留地址均不接受。主机按标准地址解析后的字面值判断，覆盖映射型 IPv6，检查不发出网络请求。查询参数与片段中的普通文本不视为路径。保留的地址维持原文本。
- 在所有层级净化文本型 `copyHtml`。允许普通文字以及 `a b br div em i img li ol p small span strong ul`。允许全局 `class title aria-label`，图片允许 `alt`。链接的 `href` 和图片的 `src` 须满足地址约定，也可使用简单的页内锚点。按实体还原后的含义校验地址。嵌入容器、表单、脚本、样式及其他不可见的活动内容连同子内容移除。其他未列入的标签只移除标签本身。清除注释、处理指令、事件等未允许的属性和孤立闭合标记。输出标签和属性使用小写，属性使用双引号，保留合法文案与链接。
- 在所有层级净化文本型 `badgeStyle`。只接受 `color`、`background-color`、`font-weight`、`border-radius`、`text-align`。颜色可用三、四、六、八位十六进制或 `black white red blue green gold navy teal transparent`。字重为 `normal bold` 或百位数值 100–900。圆角为 `0` 或 1–64 像素，位置为 `left center right`。按去掉注释并解释转义后的实际声明判断。合法属性和值小写且去掉外围空格，分号连接。属性首次出现的位置决定顺序，最后一个合法值生效。

返回 `ok`、`config`、`removed: {addresses, keys}`、`duplicate_codes: [{market, code, activities}]` 和 `exclusion_cycles: [{market, cycle}]`。计数只统计删掉的配置地址字段及保留键。闭环按方向识别，旋转到字典序最小节点作为首尾，各个方向独立。组和环按字段字典序排列。

## 发布包

根目录 `promo-release.json` 的三个对象分别是 `entries`、`modules` 和 `activities`，均以标识为键。入口和模块声明 `file`、可选 `integrity` 与 `imports`，其中 `imports` 是模块标识列表。活动声明 `entry`、`components`（弹窗、领券等槽位到模块标识的映射）和可选 `media`（包内资源路径列表）。所有包内路径均是相对包根的正斜杠路径，不含空段或点段。目录与符号链接不作为普通资产。

- `orphan_assets` 递归列出清单未引用的普通文件，排除清单本身和扩展名为 `.map` 的文件。
- `broken_refs: [{owner, ref, reason}]` 报告缺失文件（`missing_file`）、非法路径（`invalid_path`）、未知入口和模块（`unknown_entry`、`unknown_module`）。持有者格式为 `entry:标识`、`module:标识`、`activity:标识:entry`、`activity:标识:component:槽位`、`activity:标识:media`。组件指向已声明但缺失的文件时，组件槽位也报告该文件。
- `integrity_failures: [{owner, file, reason}]` 中入口无任何强摘要声明报 `weak_or_missing`。文件存在且任何已声明的 `sha256-`、`sha384-` 或 `sha512-` 摘要与内容不符时报 `mismatch`，包括带这些前缀但摘要内容格式无效的声明。弱摘要不参与核对。
- `module_cycles` 是模块依赖闭环列表，旋转规范与活动互斥环相同。
- `credential_locations: [{file, line, column, source, source_line, source_column}]` 记录已声明脚本中符合 `PROMO_DEMO_[A-Z0-9]{16,}` 的演示占位标记，只输出位置。生成行列和原始行列从一开始，列按 UTF-16 单元计。识别带查询或片段的外链、带字符集参数的内联映射，以及分段的第三版源码映射。映射取同生成行上不晚于标记的最后一段，空映射段只界定范围，后续分段的列偏移只作用于首行。映射里的相对路径和源目录以所属映射文件为基准，内联映射以脚本为基准。不可定位时原始位置三项为 `null`。

成功结果另含 `ok: true`。发现项去重，文件和持有者等文本按字典序排列，同一生成文件的位置按行列排列。标准活动批次的净化与审计合计上限为 0.45 秒、180 MiB 峰值驻留内存。
