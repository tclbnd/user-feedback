# cardshield

协作白板和共享文档的卡片插件清单净化及离线发布审计。工程使用 Node.js ESM，可直接在本地运行。

```sh
node cardshield.mjs clean examples/retro.json
node cardshield.mjs audit <release_dir>
node cardshield.mjs bench
node --test tests/test_basic.mjs
```

## 净化

`clean` 读取一个 JSON 对象。宿主提供 `hostPolicy`，其中 `capabilities` 和 `origins` 分别声明本次可授予的权限及可通信来源，规范化后去重升序。卡片按输入顺序处理。标识以小写字母开头，后接小写字母、数字、下划线或连字符，总长不超过 48，保留第一个有效同名声明。清除输入所有层级的原型保留键 `__proto__`、`constructor`、`prototype`。

| 卡片字段 | 约定 |
| --- | --- |
| `capabilities` | 允许宿主授予的 `document.read`、`document.write`、`board.selection`、`view.resize`、`storage.local`。写入要求宿主授权且卡片声明读取。保留有效权限在原数组中的次序。 |
| `messageOrigins` | 来源采用完整的 HTTPS origin，允许根路径的尾斜杠，无路径参数、查询或片段。按标准 URL 来源规范化后与宿主精确比对，保留首个有效声明和输入顺序。 |
| `thumbnail`、`actions` | 缩略图和动作的地址只接受明确的公开 HTTPS，并可带查询串。拒绝私用及保留网络、用户信息、片段和有歧义的路径。动作每项为 `{id, capability, url}`，必须对应本卡片实际取得的权限；同名动作保留第一条有效声明。 |
| `view`、`style` | 保留静态卡片布局、标题、文字强调、列表、图文和普通按钮。保留允许的文字说明和尺寸字段。链接与图片限公开 HTTPS，链接另允许简单页内定位。活动容器与其内容需要去掉。独立和行内样式只接受静态颜色、字形、对齐、装饰、宽度和间距，写成 `属性: 值` 并以分号加空格拼接。 |

净化只处理本地数据。来源与目标判定依据输入字面和解析结果。未通过的缩略图字段移除，存在但类型错误的展示字段清空。缺失或类型错误的能力、消息来源、动作数组视为空数组。

## Output

`clean` 返回 `ok`、净化后的 `config`、去重升序的 `card_violations` 及各项计数。卡片业务元数据保留。

- 每个无效或重复卡片计入 `blocked_cards`，不再检查其子字段。
- 每个未授权、未知或重复的声明分别计入 `blocked_capabilities` 或 `blocked_origins`。
- 每个无效缩略图或动作计入 `blocked_targets`。
- 每个发生改写的视图字段计入 `rewritten_view_fields`。
- 每个删去的原型保留键计入 `removed_keys`，被删键的整棵子树随之移除。

诊断形如 `card:<id>:<reason>`，非法标识用 `(invalid)`。原因名为 `id`、`capability`、`origin`、`thumbnail`、`action`、`view` 或 `style`。

`audit` 读取发布目录顶层的 `card-release.json`，审计 `plugins/` 内的文件。清单形如：

```json
{
  "plugins": [{
    "id": "retro",
    "entry": {"file": "plugins/retro/start.js", "integrity": "sha384-…", "imports": ["panel"]},
    "chunks": {"panel": {"file": "plugins/retro/panel.mjs", "critical": true, "integrity": "sha512-…", "imports": ["poll#model"]}}
  }]
}
```

入口报告键为 `<plugin>#@entry`，分片报告键为 `<plugin>#<chunk>`。依赖支持本插件内的短键和带插件前缀的完整键。每个插件只接受归属目录 `plugins/<plugin>/` 中的普通文件。入口和明确标为 `critical: true` 的分片需要强摘要，其余分片的摘要可选。重复插件标识取第一条。

### 发布报告

成功生成报告时输出单个 JSON 对象并退出 0，`ok` 为真。无法读取输入、输入无效或命令用法错误时退出 2，诊断写入标准错误。

- `orphan_assets` 按路径升序列出未登记的普通文件，排除 `.map`。路径采用正斜杠，拒绝越界及符号链接引用。
- `broken_refs` 为 `{entry, ref, reason}` 数组，按列升序去重。原因是无效或越界的路径 `invalid_path`、已登记但不存在的文件 `missing_file` 或无对应登记的依赖键 `missing_key`。
- `sri_failures` 为 `{entry, file, reason}` 数组，按列升序。摘要以文件原始字节计算，接受标准 Base64 的 SHA-256、SHA-384、SHA-512。若有多个摘要，以出现的最强识别算法为准，同强度任一匹配即可。存在可识别摘要且比对失败时报 `mismatch`，强制项缺少 SHA-384 或 SHA-512 时报 `weak_or_missing_sri`。
- `import_cycles` 列出全部简单有向环，旋转到字典序最小节点开头，末尾重复起点，按节点序列排序。同一环的不同起点只报告一次。
- `secret_findings` 检查发布树内 JavaScript 或样式产物所声明的最后一个源码映射。支持本地外链、内联以及 v3 普通和分段映射。源码路径按映射自带的源码根解析。识别 AWS 访问键、GitHub 令牌、Stripe 在线密钥及私钥头部，种类分别为 `aws_key`、`github_token`、`stripe_key`、`private_key`。对同一产物中的每个原文路径、原文行和种类，输出其最早生成坐标。输出字段是 `gen_file`、`gen_line`、`gen_col`、`orig_source`、`orig_line`、`kind`，以生成文件及坐标升序排列，同坐标按种类、原文路径及原文行升序。行列从一开始，列按 UTF-16 单元计。只读发布树中的映射与映射内嵌的源码正文，报告不回显凭据。

映射格式参照 [ECMA-426](https://tc39.es/ecma426/)。

### 基准

`bench` 处理 5,760 张卡片和 720 个发布文件，发布样本在内存中生成。输出 `ok`、内部耗时 `elapsed_sec`、保留的能力声明数 `retained`、审计文件数 `audited` 和映射定位数 `findings`。含进程启动的总耗时不得超过 0.45 秒，峰值驻留内存不得超过 180 MiB。
