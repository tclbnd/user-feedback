# formshield

离线净化低代码表单定义，并审计表单渲染器发布目录。使用 Node.js ESM，零第三方依赖。

## 命令入口

    node formshield.mjs clean <form.json>
    node formshield.mjs audit <release_dir>
    node formshield.mjs bench
    node --test tests/test_basic.mjs

命令成功时输出单个 JSON 对象。发现发布问题时返回退出码 0。参数错误返回 2，输入无法解析返回 1。

## 表单定义

`schema` 携带 JSON Schema，顶层 `properties` 声明可用于条件的字段。`fields` 为展示顺序排列的控件数组，按 `id` 标记，控件可声明 `visibleWhen`、`validateWhen`、`dataSource`、`hint`、`helpHtml` 和 `helpStyle`。`workflow` 中每条审批步骤可声明 `id` 与 `when`。`submit` 为可选的提交记录，内含 `url`。保留普通配置与顺序，递归移除原型保留键。

条件接受已声明字段，形式为字段名或 `fields.字段名`。字段名为 ASCII 字母或下划线开头的标识符，最多 64 位，内建名称保留。允许双引号字符串、有限十进制数字、布尔值和 `null`，括号、`!`、比较、等号比较及 `&&`、`||`。函数仅有 `filled(x)`、`length(x)`、`contains(x,y)`，参数为同一文法中的表达式。例如 `filled(fields.city) && length(city) >= 2`。条件最多 4,096 字符、256 个词元、24 层括号、调用或一元嵌套。整条条件须有效，离线净化过程中不执行定义。

`dataSource.url` 与 `submit.url` 使用明确的公开 HTTPS 地址。地址不得携带账号信息、内部网络目的地或含义有歧义的路径。`dataSource` 可带 `labelKey`、`valueKey` 指向返回记录的普通字段，并可用 `dependsOn` 数组引用当前表单字段。选择键以 ASCII 字母开头，可接字母、数字、连字符与下划线，最长 64 位，避开保留名。一个联动或提交记录无效时去除整条记录。

提示与帮助区允许普通段落、标题、列表、引用、代码、链接和图片。活动容器连同内部内容移除。链接和图片可用受许可的 HTTPS、相对路径或锚点。展示内容只保留安全属性，样式限静态颜色、对齐和字重，规范为 `属性: 值`。净化再次运行应得到相同内容。

## 渲染器发布目录

根目录可含 `form-release.json`。`entry` 登记渲染器入口，`controls` 与 `chunks` 为按名字索引的对象。每条记录含 `path`、`integrity`、可选的 `critical` 与 `requires`。引用键为 `renderer`、`control:<name>` 或 `chunk:<name>`。后两种名字以 ASCII 字母开头，后接 ASCII 字母、数字、连字符或下划线，最多 64 位，避开原型保留名。例如

    {"entry":{"path":"publish/ui.mjs","requires":["control:city"]},"controls":{"city":{"path":"publish/controls/city.mjs","requires":["chunk:list"]}},"chunks":{"list":{"path":"publish/chunks/list.mjs","critical":true}}}

引用路径指向 `publish/` 内普通文件，入口和关键资源须使用 SHA-384 或 SHA-512。所有现存登记项的已识别摘要与原始字节逐一比对，错误摘要优先记 `mismatch`。其余缺少强摘要的必需项记 `weak_or_missing_sri`。

扫描发布目录下 JavaScript 文件的最后一条映射注解。支持发布目录内相对映射地址、内联 JSON、普通 v3 和分段 v3 映射。使用映射段和源根定位 `sourcesContent` 中凭据所在行，可识别访问密钥、服务令牌、私钥标志及常见凭据字段的字面赋值。每个生成文件的同一来源、行、种类取最早生成坐标。生成列以 UTF-16 单元计，输出行列从 1 开始。缺少对应映射点时没有发现项。来源名只用于报告。

## Output

- `clean` 返回 `ok`、`config`、`form_violations` 和四项计数。`blocked_endpoints` 按移除的记录计，`blocked_expressions` 按删除的条件字段计，`sanitized_fields` 按变化的文案或样式字段计，`removed_keys` 按移除的保留键计。问题键为 `field:<id>:<field>`、`step:<id>:when` 或 `form:submit`。缺少 `id` 时使用零起始数组位置，问题升序去重。
- `audit` 返回 `ok`、`orphan_assets`、`broken_refs`、`sri_failures`、`import_cycles` 和 `secret_findings`。孤儿资产按路径升序并排除映射文件。损坏引用项为 `{entry, ref, reason}`，原因是 `missing_file`、`missing_key`、`invalid_path` 或 `invalid_key`，按字段顺序排序、去重。摘要项为 `{entry, file, reason}`，也按字段顺序排序。重复依赖边只记录一次。每条简单有向环从字典序最小的节点开始，末尾重复起点，所有环按路径逐项升序。
- 凭据发现项为 `{gen_file, gen_line, gen_col, orig_source, orig_line, kind}`，按生成文件、生成行列、种类、原始来源和原始行排序。`kind` 取 `aws_access_key`、`github_token`、`stripe_secret`、`private_key` 或 `embedded_credential`。
- `bench` 净化 3,072 个控件定义并审计 192 个发布文件，返回 `ok`、`elapsed_sec`、`retained`、`audited` 和 `findings`。`retained` 为基准里保有联动源的控件数。进程总耗时不超过 0.45 秒，峰值驻留内存不超过 180 MiB。性能门禁计入进程启动和临时素材清理。

源码映射格式参见 [ECMA-426](https://tc39.es/ecma426/)。
