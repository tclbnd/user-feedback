# ssgshield

离线净化静态站点投稿，并审计发布目录。使用 Node.js ESM，零第三方依赖。

## 命令入口

    node ssgshield.mjs clean <articles.json>
    node ssgshield.mjs audit <release_dir>
    node ssgshield.mjs bench
    node --test tests/test_basic.mjs

命令成功时输出单个 JSON 对象。发现发布问题时返回退出码 0。参数错误返回 2，输入无法解析返回 1。

## 稿件契约

编辑器将文章元数据与正文分开导出。根对象下的 `articles` 为数组，每条形如 `{"slug":"field","frontmatter":{"title":"田野记","canonical":"https://journal.example.test/field","cover":"/photos/field.png","summary":"<p>随记</p>"},"body":"<p>正文</p>"}`。保留稿件顺序、普通元数据和扩展字段，递归移除原型保留键。

`frontmatter.canonical`、`frontmatter.embed` 使用明确的公开 HTTPS 地址，`frontmatter.cover` 还接受站内相对路径。地址不得携带账号信息、内部网络目的地或含义有歧义的路径。判断基于字面地址，整个流程离线。拒绝的字段从原位置删除。

`body` 和 `frontmatter.summary` 支持静态排版。普通段落、标题、列表、引用、代码、链接及图片可继续展示。活动容器连同内部内容移除，注释和非展示属性去除。链接属性接受公开 HTTPS、无歧义的相对路径和页内锚点。行内样式只保留静态颜色、对齐、字重，按 `属性: 值` 序列化。净化再次运行应得到相同内容。

`{{< note >}}...{{< /note >}}` 和 `{{< quote >}}...{{< /quote >}}` 生成引用块。`{{< figure "地址" "说明" / >}}` 生成图片和说明，两个参数均为双引号字符串。内容可以嵌套，最多八层，每个字段最多处理 128 个记号。未知、失配、不安全或超额的记号被剔除，普通段落仍可保留。记号在正文净化前解析，输出适用相同的展示约束。

## 发布目录

根目录可含 `site-release.json`。`pages`、`assets`、`layouts` 均为按名字索引的对象，条目登记 `path`、`integrity`、可选的 `critical` 与 `requires`。名字以 ASCII 字母开头，后接 ASCII 字母、数字、连字符或下划线，最多 64 位，避开原型保留名。例如

    {"pages":{"index":{"path":"publish/index.html","requires":["asset:theme","layout:base"]}},"assets":{"theme":{"path":"publish/css/theme.css"}},"layouts":{"base":{"path":"publish/layout/base.html"}}}

引用使用 `page:<name>`、`asset:<name>` 和 `layout:<name>`。路径须明确指向 `publish/` 下的普通文件。页面入口和 `critical: true` 的条目使用 SHA-384 或 SHA-512。对所有存在的条目，识别前缀的摘要必须和文件原始字节的标准 Base64 摘要完全匹配。对比失败优先记 `mismatch`，其余缺少强摘要的必需项记 `weak_or_missing_sri`。

扫描 `publish/` 下 JavaScript 文件的最后一条映射注解。支持发布目录内的相对映射地址和内联 JSON 映射。按 v3 普通或分段映射、源根和累积坐标还原 `sourcesContent` 中凭据所在行，可识别访问密钥、服务令牌、私钥标志及常见凭据字段的字面赋值。每个生成文件的同一来源、行和种类取最早生成坐标。生成列以 UTF-16 单元计，输出行列从 1 开始。缺少对应映射点时没有发现项。映射路径只在发布目录中解析，来源名只用于报告。

## Output

- `clean` 返回 `ok`、`config`、`site_violations` 及四个计数。`blocked_urls` 按删除的元数据地址计，`blocked_shortcodes` 按拒绝的记号计，`sanitized_fields` 按变化的展示字段计，`removed_keys` 按移除的保留键计。问题使用 `article:<slug>:<field>`，短代码另加 `:shortcode`。缺少 `slug` 时使用零起始数组位置。问题升序去重。
- `audit` 返回 `ok`、`orphan_assets`、`broken_refs`、`sri_failures`、`import_cycles` 和 `secret_findings`。孤儿资产按路径升序，排除映射文件。损坏引用项为 `{entry, ref, reason}`，原因是 `missing_file`、`missing_key`、`invalid_path` 或 `invalid_key`，按字段顺序排序并去重。摘要项为 `{entry, file, reason}`，也按字段顺序排序。重复边只记录一次。每条简单有向环从字典序最小的节点出发，末尾重复起点，所有环按路径逐项升序。
- 凭据发现项为 `{gen_file, gen_line, gen_col, orig_source, orig_line, kind}`，按生成文件、生成行列、种类、原始来源和原始行排序。`kind` 取 `aws_access_key`、`github_token`、`stripe_secret`、`private_key` 或 `embedded_credential`。
- `bench` 净化 3,072 篇文章并审计 192 个发布文件，返回 `ok`、`elapsed_sec`、`retained`、`audited` 和 `findings`。`retained` 是保留稿件数扣除拒绝的基准地址数。总耗时不超过 0.45 秒，峰值驻留内存不超过 180 MiB。性能门禁计入进程启动和临时素材清理。

源码映射格式参见 [ECMA-426](https://tc39.es/ecma426/)。
