# StorageShield

理赔附件入口在签发上传许可前审核保单批次配置，交付前另行扫描本地分发目录。Node.js 20+，所有命令只读取本地输入。配置及产物均按 UTF-8 处理，无网络请求。

## 命令

- `node storageshield.mjs clean <file|->` 读取对象 `{"policies":[…]}`，按原序输出 JSON 数组。
- `node storageshield.mjs audit <directory>` 读取该目录的 `release.json` 和 `dist/`，输出一个 JSON 对象。
- `node storageshield.mjs bench` 回放 1200 条配置及 144 项发布资产。输出 `ok, policies, accepted, assets, located, seconds, rssMiB`，正确结果接收 800 条并还原 48 处。单次回放须在 0.45 秒内完成，峰值 RSS 不超过 180 MiB。计时覆盖回放和夹具准备，RSS 以进程最大驻留量计。
- `node --test tests/test_basic.mjs` 运行基础示例。运行命令失败或顶层 JSON 无效时以退出码 1 写诊断，业务拒绝及审计发现用退出码 0 报告。

## 上传配置

每条输入具有字符串 `id`、`uploadUrl`、可空的 `callbackUrl`、整数 `maxBytes`（1 至 67108864）和 `expiresSeconds`（1 至 900）、非空 `mime`、`extensions` 数组、布尔 `publicBucket`、数组 `cors`。可选字段 `headers`、`filenameNote`、`description` 分别默认为空对象、空串和空串。

- 地址为绝对 HTTPS URL。原始地址不得含空白、反斜杠、控制字符及凭据分隔符。路径按百分号编码反复解码检查，最多五次，禁止多重路径分隔开头、反斜杠和独立的上级目录段。公用主机名应含域名后缀，拒绝本机及私有用途后缀。字面地址仅接受公共单播，拒绝保留、私网、环回、链路本地、云元数据、映射地址及文档地址。审核是离线的，仅检查给出的地址。
- 允许的 MIME 类型为 `image/png`、`image/jpeg`、`image/webp`、`application/pdf`、`application/octet-stream`、`text/plain`。允许的后缀为 `.png`、`.jpg`、`.jpeg`、`.webp`、`.pdf`、`.bin`、`.txt`。输入比较不区分大小写，输出小写。任一危险项会使整条拒绝。
- 跨域来源限 HTTPS origin，可带端口及一个结尾斜杠。私有桶可用通配来源。响应头名称不区分大小写，输出小写。只接受附件式 `content-disposition`（可附带双引号包裹的 ASCII 普通文件名）、`cache-control` 的 `private` 和 `no-store`、`x-content-type-options: nosniff`。重复名称和含控制字符的值拒绝。
- 深处出现自有键 `__proto__`、`constructor` 或 `prototype` 时拒绝整条。未知的普通元数据不进入输出。

成功记录是 `{id, accepted: true, policy: {...}}`，保留上述已知配置字段（`id` 除外）。拒绝记录是 `{id, accepted: false, reasons: [...]}`。无有效记录或标识时只报 `policy`（`id` 为 null），污染键只报 `pollution`，其余原因依次为 `upload-url, callback-url, mime, extension, size, expiry, cors, headers`。

### 预览

两个预览字段收同一种短标记文本。保留 `a b br code div em i li ol p span strong ul`，标签和属性写小写，属性采用双引号。空间内的文字保留，实体解码后重新转义。普通未列标签移除外壳，脚本、样式、内嵌浏览、模板、表单文字容器、矢量及多媒体等危险容器连内容移除。标准及非标准闭合的注释整体丢弃，跨注释的标记不能重新拼成活动内容。允许 `title`，链接的 `href` 可以是公共 HTTPS 或站内根相对路径。先还原命名及数值实体再判定链接，所有事件属性丢弃。样式仅逐项保留安全的颜色、字重和文本装饰，按 `属性:值` 以分号连接。颜色是字母颜色名或三、四、六、八位十六进制，粗细为 normal、bold 或整百，装饰为 none、underline、line-through。

## 发布清点

`release.json` 顶层是 `{"modules":{模块键:条目}}`。条目有 `entry`、`worker`、可选 `chunks:[{file,critical}]`、`imports:[模块键]`、`integrity:{相对路径:摘要}`。前两项必须登记并存在。产物相对于 `dist/`，使用正斜线，不接收空路径、点段或目录逃逸，不沿符号链接读文件。

`issues` 每项为 `{code,module,file}`，按这些字段的二进制字符串顺序排序，缺省项用 null。错误码为 `missing-entry`、`missing-worker`、`missing-chunk`、`missing-dependency`（file 是缺少的键）、`orphan`（排除 .map）、`weak-digest`、`mismatch`、`bad-map`。入口、工作线程和关键分片必须有强摘要。摘要为单个 SHA-256、SHA-384 或 SHA-512 标记加标准 Base64 值，例如 `sha256-…`。非关键资产允许无摘要，已提供但算法前缀未知时报 weak-digest；使用已知算法前缀但摘要与标准 Base64 值不符时报 mismatch，包括短摘要与格式异常的摘要。同一文件被一模块重复登记时合并，并采用最严格要求。

`cycles` 列出每条简单的有向闭环，首尾是字典序最小的模块键。重复依赖不得造成重复环，反向闭环是另一条，输出按键顺序深度优先排列。

### 凭据位置

逐行审计目录中的 .js、.mjs、.cjs。识别 `UPLOAD_ACCESS_KEY`、`UPLOAD_SECRET_KEY`、`PREVIEW_SIGNING_TOKEN` 的冒号或等号字符串赋值，值至少十二个字符，限 ASCII 字母数字、下划线、斜线和连字符。结果 `credentials` 按文件及位置顺序输出 `{file,key,fingerprint,generated:{line,column},original:{source,line,column}|null}`。指纹取 SHA-256 十六进制前十二位。行列从零开始，以 UTF-16 单元计列，生成列指向字面量正文的第一字符。

用最后一个映射指令，接受带查询串或片段的本地外链、带可选 UTF-8 charset 的 Base64 内联，以及含内置映射或本地 URL 的索引分段。各分段的列偏移只作用在它的首行；段内生成列逐行重置，源序号、原始行列及名字序号的有符号增量跨行延续。使用当前生成行中不大于该列的最后一个映射段所记的原坐标，单字段段或没有落点时为 null，不外推原始列。相对源名与该映射的 sourceRoot 按路径或 URL 拼接。远程、越界、缺失及不能解析的映射报 bad-map，并仍报告生成位置。
