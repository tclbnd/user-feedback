# 企业门户主题发布检查

环境为 Node.js 22 或更新版本，无需安装依赖。所有操作都在本地完成。命令成功时输出一行 JSON，配置结构或发布清单无法读取时以非零状态退出。审计发现的问题会出现在报告里。

    node themeshield.mjs clean examples/theme.json
    node themeshield.mjs audit examples/build
    node themeshield.mjs bench
    node --test tests/test_basic.mjs

## 主题配置

输入是 JSON 对象。可选的 `tokens`、`fonts`、`icons` 是字符串字典，`css`、`header`、`footer` 是字符串。输出为 `{theme, issues}`。主题始终包含这六个字段，缺失字典填空对象，缺失文案和样式填空串。额外字段不参与发布。错误项由 `{path, code}` 表示，路径使用 JSON Pointer。任何层级的对象键 `__proto__`、`constructor`、`prototype` 都报 `reserved-key`，不进入净化结果。

- 字体和图标的资源名以字母开头，后接最多六十二位字母、数字、下划线或短横线。地址使用绝对 HTTPS。禁止协议相对地址、用户信息段（包括空用户名）、反斜杠、控制符、以及原始或百分号编码的上级路径段。主机允许公开域名样式和公网 IP，拒绝本机命名、内部域后缀、单标签主机及非公开／保留地址。IPv4 映射 IPv6 按内嵌 IPv4 分类。域名检查仅基于文本，不查询 DNS 或下载资源。丢弃的条目报 `invalid-asset`。
- 令牌名为 `--`、英文小写字母及其后的至多六十二位小写字母、数字或短横线。样式表使用 `:root`、类选择器、类后代、逗号分组，类可带 `:hover`、`:focus` 或 `:focus-visible`。属性允许令牌、`background`、`background-color`、`border-color`、`border-radius`、`border-width`、`color`、`font-family`、`font-size`、`font-style`、`font-weight`、`gap`、`letter-spacing`、`line-height`、`margin`、`padding`、`text-align`、`text-decoration`。值允许文字、数字、空格及颜色和算术标点，可配对引用，函数限 `calc`、`clamp`、`hsl`、`hsla`、`max`、`min`、`rgb`、`rgba`、`var`。注释与转义按其含义审查。拒绝所有 at-rule 和资源加载与脚本表达式，包括注释及十六进制转义混淆的形式。丢弃的规则、声明、令牌报 `invalid-css`。
- 文案限 `a b br em i p small span strong`。只允许链接的 `title` 和 `href` 属性。链接目的地限通过上述地址策略的 HTTPS、单斜杠开头的站内路径和简单页内跳转。多层实体编码不得改变准入结果。移除注释（含 `--!>` 等闭合）、禁用嵌入及其内容、事件和其他属性。保留普通文字和安全标签，输出平衡的片段，净化文案不另计入 `issues`。

## 静态发布清单

目录根部包含 `manifest.json`。`modules` 以模块键为索引，每项提供相对发布目录的 `file`，可选 `imports`（模块键数组）、`integrity`（一个摘要）、`critical`（关键样式标记）和 `tokens`（生成文件中要追溯的字面令牌）。`entries` 是入口模块键数组。独立静态资源以可选的 `fonts`、`styles`、`assets` 路径数组声明。所有资产路径都用正斜杠且应留在发布目录内，符号链接不算已发布文件。

- `orphans` 是递归发现的未声明普通文件相对路径，从小到大排列。排除清单和所有 `.map`。
- `missingFiles` 为 `{path, role, module?}`，角色是 `entry`、`module`、`font`、`style` 或 `asset`。独立资源不带 `module`。未声明的依赖和入口键分别以 `{module, key}` 和 `{module:null, key}` 放入 `missingDependencies`。
- `integrity` 为 `{module,status}`。入口和 `critical: true` 的样式文件强制带摘要。算法仅允许 `sha256-`、`sha384-`、`sha512-`，后面跟标准 Base64。强前缀下任何与实际摘要不符的内容都报 `mismatch`，其他算法报 `unsupported`，必需摘要缺失报 `missing`，完全相符报 `ok`。可选且未声明的摘要、文件缺失时不产生此项。
- `cycles` 为有向环的模块键数组列表。每个简单环从字典序最小键开始，末尾不重复首键，自环为单键。环按数组字典序输出，保留边方向。
- `mappings` 为 `{module,token,generated,original}`。生成坐标基于令牌第一次字面出现，行列从零起，列按 UTF-16 计。原始位置取同行最近的不超过目标列的段，返回 `{source,line,column,name?}`。支持 SourceMap v3 外链（解析真实文件时忽略查询与片段）、内联 Base64（含 UTF-8 字符集参数）与索引分段（内嵌或相对发布目录的外链）。叶子映射的 `sourceRoot` 是相对源名的目录前缀。分段列偏移只作用于分段首行，映射状态中只有生成列在新行重置。无法定位时 `original` 为 `null`，`reason` 取 `missing-token`、`missing-map`、`invalid-map` 或 `unmapped`。令牌找不到时 `generated` 也为 `null`。

审计按路径或模块键排序。同一模块内的依赖和令牌去重排序。基准含一千份站点配置的净化和四百零八个模块的递归审计，计量命令完整运行耗时与峰值驻留内存，目标分别为 0.45 秒和 180 MiB。

地址和映射规范来源见 IANA 的 [IPv4](https://www.iana.org/assignments/iana-ipv4-special-registry/) 与 [IPv6](https://www.iana.org/assignments/iana-ipv6-special-registry/) 特殊地址登记表，以及 [ECMA-426](https://tc39.es/source-map/)。
