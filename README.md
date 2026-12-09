# mailshield

事务邮件模板上线前的离线净化与发布审计。工程使用 Node.js ESM，可直接在本地运行。

```sh
node mailshield.mjs clean examples/notice.json
node mailshield.mjs audit <release_dir>
node mailshield.mjs bench
node --test tests/test_basic.mjs
```

## 净化

`clean` 读取一个 JSON 对象。`senderDomains` 由邮件网关提供，包含获准的公开域名。域名按小写规范化并排序去重。邮件须使用单个 ASCII 邮箱地址，投递域须等于获准域或位于其子域。忽略空值与无效授权。清除整份输入中所有层级的原型保留键 `__proto__`、`constructor`、`prototype`。

`templates` 是按投递顺序排列的对象数组。`id` 为小写字母开头的标识，后接小写字母、数字、下划线或连字符，总长不超过 48 个字符。保留首个有效的同名模板。

- `envelope.from` 是必填发件人。发件人无效时整份模板不进入投递。可选 `replyTo` 和 `subject` 无效时丢弃。信封字段和自定义头均不得含控制字符或行分隔符。
- `envelope.headers` 只接受字符串值和由字母数字及连字符组成的自定义 `X-` 头。转发、信封、原发件人、传输及认证用途保留给网关。头名按小写输出，保留第一个有效值。
- `links` 只接受 `unsubscribe` 和 `receipt`。链接及正文图片限明确的公开 HTTPS 地址。正文锚点另允许简单的页内定位。地址检查依据字面与解析结果，拒绝私用或保留网络、用户信息和有歧义的路径，允许查询串。操作过程中无需 DNS 或网络请求。
- `html` 保留段落、表格、基础排版、文字强调、链接和图片。危险容器的内容一并删除。图片须保有安全的来源才输出。保留必要的文字说明、图片尺寸、表格尺寸及跨格属性。`style` 和行内样式只保留静态颜色、字形、对齐、装饰、宽度及间距声明，写成 `属性: 值` 并以分号加空格拼接。存在但类型错误的正文或样式字段清空。

## Output

`clean` 输出 `ok`、净化后的 `config`、去重升序的 `mail_violations` 和下列计数。除指定字段和原型保留键外，业务元数据原样保留。

| 计数 | 口径 |
| --- | --- |
| `blocked_templates` | 每个无效标识、重复标识或无效发件人导致的模板移除 |
| `blocked_headers` | 每个无效的发件人、回复地址、主题或自定义头，错误的整个头容器算一次 |
| `blocked_links` | 每个被拒绝的外链字段，错误的整个链接容器算一次 |
| `rewritten_body_fields` | 每个实际改写的 `html` 或 `style` 字段 |
| `removed_keys` | 每个删除的原型保留键，被删键的整棵子树随之移除 |

诊断形如 `template:<id>:<field>`，非法标识用 `(invalid)`。字段名取 `id`、`from`、`replyTo`、`subject`、`headers`、`links`、`unsubscribe`、`receipt`、`html` 或 `style`。整份被拒绝的模板停止检查后续信封、链接和正文。

`audit` 读取发布目录顶层的 `mail-release.json`，审计 `mail/` 内的文件。清单形如：

```json
{
  "templates": {"statement": {"file": "mail/statement.html", "integrity": "sha384-…", "partials": ["footer"]}},
  "partials": {"footer": {"file": "mail/partials/footer.html", "integrity": "sha512-…", "assets": ["logo"]}},
  "assets": {"logo": {"file": "mail/media/logo.png", "integrity": "sha384-…"}}
}
```

三个表按各自的标识命名，报告使用 `template:<id>`、`partial:<id>`、`asset:<id>`。模板和片段的 `partials` 与 `assets` 各自引用同名表中的键，资产是叶节点。模板和片段需要强摘要，资产的摘要可选。仅登记确实存在且位于 `mail/` 的普通文件。

### 发布报告

成功生成报告时输出单个 JSON 对象并退出 0，`ok` 为真。无法读取输入、输入无效或命令用法错误时退出 2，诊断写入标准错误。

- `orphan_assets` 按路径升序列出未登记的普通文件，排除 `.map`。路径采用正斜杠，拒绝越界及符号链接引用。
- `broken_refs` 为 `{entry, ref, reason}` 数组，按列升序去重。原因是无效或越界的路径 `invalid_path`、已登记但不存在的文件 `missing_file` 或无对应登记的依赖键 `missing_key`。
- `sri_failures` 为 `{entry, file, reason}` 数组，按列升序。摘要以文件原始字节计算，接受标准 Base64 的 SHA-256、SHA-384、SHA-512。若有多个摘要，以出现的最强识别算法为准，同强度任一匹配即可。存在可识别摘要且比对失败时报 `mismatch`，强制项缺少 SHA-384 或 SHA-512 时报 `weak_or_missing_sri`。
- `import_cycles` 列出全部简单有向环，旋转到字典序最小节点开头，末尾重复起点，按节点序列排序。同一环的不同起点只报告一次。
- `secret_findings` 检查发布树内 JavaScript 或样式产物所声明的最后一个源码映射。支持本地外链、内联以及 v3 普通和分段映射。源码路径按映射自带的源码根解析。识别 AWS 访问键、GitHub 令牌、Stripe 在线密钥及私钥头部，种类分别为 `aws_key`、`github_token`、`stripe_key`、`private_key`。对同一产物中的每个原文路径、原文行和种类，输出其最早生成坐标。输出字段是 `gen_file`、`gen_line`、`gen_col`、`orig_source`、`orig_line`、`kind`，以生成文件及坐标升序排列，同坐标按种类、原文路径及原文行升序。行列从一开始，列按 UTF-16 单元计。只读发布树中的映射与映射内嵌的源码正文，报告不回显凭据。

映射格式参照 [ECMA-426](https://tc39.es/ecma426/)。

### 基准

`bench` 处理 5,600 个邮件模板和 672 个发布文件，发布样本在内存中生成。输出 `ok`、内部耗时 `elapsed_sec`、保留的模板数 `retained`、审计文件数 `audited` 和映射定位数 `findings`。含进程启动的总耗时不得超过 0.45 秒，峰值驻留内存不得超过 180 MiB。
