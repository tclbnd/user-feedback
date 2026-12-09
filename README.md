# castshield

播客专辑嵌入播放器的本地配置净化与前端分包审计。需要 Node.js 20+，无第三方运行依赖。工具只读取给定的本地资料，不执行分包、不发起网络请求。

```sh
node castshield.mjs clean examples/catalogue.json
node castshield.mjs audit examples/site
node castshield.mjs bench examples/catalogue.json examples/site
node --test tests/test_basic.mjs
```

每条命令输出一个 JSON 对象。读不到输入、JSON 无效、顶层形态不符或用法错误时输出 `{ "ok": false, "error": "…" }` 并以 1 退出。审计列出待修项仍算成功，退出码为 0。模块另外导出同步的 `cleanCatalogue(value)` 与 `auditBundle(directory)`，`bench` 返回 `{ ok, clean, audit }`。

## 配置净化

`clean` 接受任意层级的专辑目录对象，递归处理下列键，其余键和值原样保留，返回 `{ ok, config, dropped }`，`dropped` 为 `{ urls, keys, headers }`。

- 所有层级移除键名 `__proto__`、`constructor`、`prototype` 的整棵子树，每个被移除的键计一次 `keys`。
- 所有层级校验 `feedUrl`、`audioUrl`、`coverUrl`。只接受 `https://` 开头、主机为公网域名或公网 IP 字面量的地址，通过的保留原字符串，其余删除该键并计一次 `urls`。端口为空或 443。拒绝协议相对形式、非 HTTPS、空白与控制字符、反斜杠、用户信息段（含只有 `@` 的空用户信息）、路径中反复百分号解码后出现的 `.` 或 `..` 段。主机按标准地址解析后的字面值判断，覆盖十进制与十六进制整数形态的 IPv4；私有、共享、回环、链路本地、测试文档、组播、保留地址，以及任意形态的 IPv4 载体 IPv6（映射、兼容、转换）、6to4、Teredo、文档前缀和非全球单播 IPv6 均不接受；单标签主机、纯数字顶级标签、末尾点号，以及 `local`、`internal`、`localhost`、`home`、`corp`、`lan` 等私有用途顶级标签不接受。判断不发出任何请求。
- 所有层级净化字符串 `notesHtml`。保留普通文字与 `a b br code em i li ol p small span strong ul`，保留全局属性 `class lang title` 及链接的 `href`。`href` 按字符引用反复还原后的实际值判断，只接受符合上条地址约定的地址或简单页内锚点。注释（含 `--!>` 形态）、处理指令、声明、事件属性和其他未列出的属性清除。脚本、样式、图形、公式、模板、框架、表单、媒体等不可见或可执行容器连同子内容整块移除，嵌套的同类容器按层配对；其他未列出的标签只移除标签本身，文字保留。输出标签与属性名小写、属性值双引号并转义，不留孤立闭合标记，对自身输出再次净化结果不变。
- 所有层级净化字符串 `themeCss`。只接受 `accent-color`、`font-style`、`letter-spacing`、`opacity`、`text-transform`。颜色为三、四、六、八位十六进制或 `black white amber violet slate teal transparent`；字形为 `normal italic oblique`；字距为 `0` 或 1–16 像素；不透明度为 `0`、`1` 或两位以内小数；字形变换为 `none uppercase lowercase capitalize`。先去掉注释并解释反斜杠十六进制转义再判断，合法声明小写去空格后用分号连接，顺序取属性首次出现的位置，取值取最后一个合法值。
- 所有层级把对象型 `playerHeaders` 作为请求头清洗。头名统一小写，同一头名存在多个大小写写法时全部移除。头名须为合法 token，值须为不含控制字符的字符串。`host`、`connection`、`content-length`、`cookie`、`expect`、`forwarded`、`keep-alive`、`te`、`trailer`、`transfer-encoding`、`upgrade`、`via`、`authorization` 及以 `proxy-`、`sec-`、`x-forwarded-` 开头的头名一律移除。每个被移除的条目计一次 `headers`，保留项按头名字典序输出。

## 分包审计

`audit` 读取分包目录根下的 `cast-bundle.json`，其 `shells`、`bundles`、`albums` 均以标识为键。外壳与分包声明 `file`、可选 `sri` 与可选 `needs`（分包标识列表）。专辑声明 `shell`、`widgets`（槽位到分包标识）与可选 `artwork`（包内资源路径列表）。包内路径为相对包根的正斜杠路径，不含空段、点段、冒号或反斜杠。目录和符号链接不算普通文件。持有者写法为 `shell:标识`、`bundle:标识`、`album:标识:shell`、`album:标识:widget:槽位`、`album:标识:artwork`。

- `unlisted_files` 递归列出清单未声明的普通文件，排除清单本身与扩展名为 `.map` 的文件（大小写不敏感）。
- `unreached_bundles` 列出任何专辑都到不了的已声明分包。可达起点是专辑引用的分包与其外壳的 `needs`，再沿分包的 `needs` 传递。
- `path_issues: [{owner, path, reason}]` 报告越出包边界或形态非法的路径（`out_of_bundle`）与声明了却不存在的文件（`absent`）。
- `missing_deps: [{owner, need}]` 报告指向未声明分包的 `needs` 与槽位，以及指向未声明外壳的专辑。
- `sri_issues: [{owner, file, reason}]` 只针对存在且在包内的文件。外壳与分包都必须声明 `sha384-` 或 `sha512-` 的规范 Base64 摘要，否则报 `weak`，`sha256-` 视为弱摘要。已声明的强摘要与文件内容不符时报 `mismatch`，摘要并存时逐条核对。越界与缺失的文件不进入本项。
- `dep_cycles` 列出分包 `needs` 构成的全部简单有向环，平行边与自环各算一次，每个环旋转到字典序最小成员开头并在末尾重复该成员，反方向的环单独报告。
- `leak_sites: [{file, line, column, origin, origin_line, origin_column}]` 记录已声明且存在的脚本（`.js`、`.cjs`、`.mjs`）中形如 `CASTSHIELD_SAMPLE_` 加十六位以上大写字母或数字的样例凭据，只输出位置，不回显内容。生成行列与原始行列都从一开始，列按 UTF-16 单元计。采用最后一条 `sourceMappingURL` 声明，支持带查询或片段（可百分号编码）的包内外链、带字符集参数的 Base64 内联映射，以及分段索引映射；分段可内嵌映射或指向包内映射文件，内嵌的 `sourcesContent` 不进入输出。同生成行上取不晚于该列的最后一段，只有生成列的段只界定范围，分段的列偏移只作用于该分段首行。原始路径按所属映射文件所在目录与 `sourceRoot` 解析，内联映射以脚本所在目录为基准，带方案的来源保留原值。映射缺失、版本不符或某一行的 VLQ 损坏时，对应位置的原始三项为 `null` 且不中断其余行与其余文件。

路径、持有者与环按字典序排列，凭据位置按文件再按生成行列排列。标准批次（12000 档节目、800 个分包）的 `bench` 端到端耗时不超过 0.45 秒，进程峰值 RSS 不超过 180 MiB。
