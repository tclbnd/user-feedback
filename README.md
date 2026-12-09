# mfshield

微前端模块联邦发布审计工具。处理离线部署配置和本地发布目录。Node.js ESM，零第三方依赖。

## 命令入口

```sh
node mfshield.mjs clean <federation.json>
node mfshield.mjs audit <release_dir>
node mfshield.mjs bench
node --test tests/test_basic.mjs
```

成功时标准输出为单个 JSON 对象。审计发现问题也返回退出码 0，由调用方消费报告。

## 净化契约

输入包含宿主锁定表 `hostShares: [{package, version}]` 和部署顺序排列的 `remotes`。包名为小写普通包名或带作用域的包名，宿主锁定值为完整稳定版本。重复有效记录保留第一条，拒绝的宿主条目计入共享拒绝数。

| 远端字段 | 约定 |
| --- | --- |
| `name`、`mountKey` | 以 ASCII 字母开头，后接 ASCII 字母、数字、连字符或下划线，最长 64 个字符。远端名和挂载键各自唯一，挂载键避开原型保留键和浏览器内建全局名。 |
| `remoteEntry` | 明确的可公开路由范围 HTTPS 地址，末段为 `remoteEntry.js` 或 `remoteEntry.mjs`。允许查询串。拒绝片段、凭据、非公开主机、通配主机和路径歧义。地址判断只使用输入字面量和解析结果。 |
| `shareScope` | `default` 使用宿主共享区，`isolated:<name>` 使用自身隔离区。 |
| `shared` | 数组，每项为 `{package, requiredVersion, singleton, strictVersion, providedVersion?}`。公共区只准严格单例引用宿主锁定版本，不允许声明替代版本。隔离区以自己的 `providedVersion` 匹配需求，单例仍须严格。范围仅支持完整稳定版本及其 `^`、`~` 形式，按稳定版本规则匹配，禁止主版本越界。 |
| `mountMarkup`、`mountStyles` | 可选。只保留静态展示文字和排版元素，允许普通段落、标题、列表、强调、链接、图片和按钮。链接和图片限受许可的 HTTPS、普通相对路径和页内锚点。剔除注释、活动内容容器及不受许可的属性。样式只接受静态颜色、字重和对齐声明，规范为 `属性: 值`，以分号加空格拼接。 |

从整个配置递归移除原型保留键。远端首个违规原因顺序为名称、入口、挂载、共享区，被移除的远端不再计子字段。保留远端的共享条目按输入顺序判断，同一个包以首条有效声明为准。非字符串挂载字段清空。

## Output

`clean` 返回 `ok`、净化后的 `config`、升序去重的 `federation_violations` 及四项计数。每个拒绝的远端计入 `blocked_remotes`，每个拒绝的共享条目计入 `blocked_shares`，更改的挂载字段计入 `sanitized_mounts`，删除的每个保留键计入 `removed_keys`。远端原因使用 `remote:<name>:invalid_name|unsafe_entry|unsafe_mount|foreign_scope`，模板改动使用 `remote:<name>:mountMarkup|mountStyles`，锁定表和共享条目分别使用 `host:<package>:invalid_pin`、`share:<name>:<package>:out_of_policy`。缺少名称或包名时用 `(invalid)`。

`audit` 读取根目录下的 `federation-release.json`。清单形如：

```json
{
  "containers": [{
    "name": "sales",
    "entry": {"path": "publish/sales/remoteEntry.js", "integrity": "sha384-…"},
    "exposes": {"./Summary": "summary"},
    "fragments": [
      {"id": "summary", "path": "publish/sales/views/summary.mjs",
       "integrity": "sha512-…", "critical": true, "requires": ["catalog#prices"]}
    ]
  }]
}
```

远端的入口登记为 `<name>#@entry`，入口对每个公开模块建立本地边；分片登记为 `<name>#<id>`，各自声明跨容器边。分片归属路径必须位于 `publish/<name>/`，使用正斜杠，禁止遍历、绝对路径和链接。

- `ok` 为真表示成功生成报告。
- `orphan_assets` 检查 `publish/` 下所有普通文件，排除映射文件，按路径升序输出未登记项。
- `broken_refs` 项为 `{entry, ref, reason}`，原因含 `missing_file`、`invalid_path`、`missing_key`、`duplicate_key`、`invalid_expose`，按字段顺序排序并去重。
- `sri_failures` 项为 `{entry, file, reason}`。对现存资产，三种识别的摘要前缀均比对原始字节的标准 Base64 摘要，任何不符记 `mismatch`。入口和关键分片要求 SHA-384 或 SHA-512，缺项、不识别的前缀或正确但过弱的摘要记 `weak_or_missing_sri`。排序键为 `(entry, file, reason)`。
- `import_cycles` 包含所有简单有向环，旋转至字典序最小的节点开头，尾部重复起点，去重后按路径逐项升序。
- `secret_findings` 检查发布根下 JavaScript 普通文件的最后一条源码映射注解。支持本地外链、Base64 内联、v3 普通和分段映射、源码根拼接。按源码正文识别合成或真实形态的 AWS、GitHub、Stripe 和私钥标记。同一生成文件中每个原始源码名、行、凭据种类取最早的生成映射点，仅输出 `gen_file`、`gen_line`、`gen_col`、`orig_source`、`orig_line`、`kind`。行、列均从 1 开始，列以 UTF-16 单元计。无映射点则无结果。同坐标按种类、源码名、原始行排序。映射和源码内容不会引起外部读取。

`bench` 运行 2,880 个远端配置项的净化及 416 个发布文件的综合审计。返回 `ok`、`elapsed_sec`、保留远端次数 `retained`、审计文件次数 `audited` 和映射定位次数 `findings`。含进程启动的总耗时不超过 0.45 秒，峰值驻留内存不超过 180 MiB。

公开规范参考 [IANA 特殊用途地址登记表](https://www.iana.org/assignments/iana-ipv4-special-registry/) 和 [IPv6 登记表](https://www.iana.org/assignments/iana-ipv6-special-registry/)，以及 [Webpack 共享配置](https://webpack.js.org/plugins/module-federation-plugin/) 和 [ECMA-426 源码映射](https://tc39.es/ecma426/2024/)。
