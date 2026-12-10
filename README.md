# deskshield

面向桌面壳发布流程的离线窗口配置净化与渲染产物审计。运行只需要 Node.js，结果以单个 JSON 对象输出。

```bash
node deskshield.mjs clean <desktop-profile.json>
node deskshield.mjs audit <package_dir>
node deskshield.mjs bench
node --test tests/test_basic.mjs
```

## 窗口配置

输入是 JSON 对象。顶层 `externalOpen` 是可外部打开的地址数组，`windows` 按窗口名存放 `webPreferences`、`navigation`、`exposedIpc` 和可选的 `notice`。以下配置登记了一个公告窗口。

```json
{
  "externalOpen": ["https://support.desktop.example/"],
  "windows": {
    "noticeboard": {
      "webPreferences": {"preload": "preload/notice.cjs"},
      "navigation": ["https://guide.desktop.example/"],
      "exposedIpc": ["notice:read"],
      "notice": "<p><strong>版本通告</strong></p>"
    }
  }
}
```

- `webPreferences` 固定输出 `nodeIntegration: false`、`contextIsolation: true`、`sandbox: true`、`webSecurity: true`。每个纠偏或缺失值计 `blocked_window` 一次。额外偏好不透传。可选的 `preload` 仅保留相对于包根目录的 `preload/` 下的脚本路径，移除时计同一计数。
- `externalOpen` 和 `navigation` 只保留语法明确的公网 HTTPS 地址。每移除一项计 `blocked_url`，保留项保持原文与次序。公网判断针对输入中的地址与主机名，读取过程中没有网络请求。
- `exposedIpc` 只在窗口绑定有效预加载路径时保留，通道名必须为显式的 `域:动作`。域以字母开头，后续可含字母、数字、下划线或连字符。动作还允许点。禁止通配、特权域和原型相关名称，每移除一项计 `blocked_ipc`。
- 对象的任意层级移除 `__proto__`、`constructor`、`prototype`，按移除的键计 `blocked_key`。
- 字符串 `notice` 保留段落、列表、基本强调、代码及链接正文。支持 `p strong em b i u span ul ol li br code a`，非活动元素的正文可保留。活跃容器及其内容、注释和指令须移除。属性仅允许普通 `title`、链接的安全公网 `href` 与静态 `style`。静态样式包括颜色、背景颜色、字重和下划线或删除线。
  `blocked_markup` 按移除的容器、其他不支持的开始标签、注释、指令、属性或样式声明计数，容器内部无需重复计数。
- 输出 `ok: true`、`config`、按字典序去重的 `desktop_violations` 和以上五个计数。诊断使用 `external_open`、`reserved_key` 或 `window:<窗口名>:<字段>`，通道与通告字段对应 `ipc`、`notice`。非规范的列表按空列表处理。

## 渲染包

包根目录内的 `desktop-layout.json` 以 `surfaces` 绑定每个窗口的入口、预加载与图标，`rendererModules` 登记渲染模块。各文件使用相对于包根目录的正斜杠路径。

```json
{
  "surfaces": {
    "noticeboard": {
      "entry": {"path": "render/index.html", "seal": "sha384-…"},
      "preload": {"path": "preload/notice.cjs", "seal": "sha512-…"},
      "icon": {"path": "artwork/notice.png"},
      "uses": ["notice"]
    }
  },
  "rendererModules": [
    {"key": "notice", "path": "render/notice.mjs", "eager": true, "seal": "sha384-…", "uses": []}
  ]
}
```

| 输出字段 | 契约 |
| --- | --- |
| `ok` | 成功生成报告时为 `true`，报告中的问题由下列字段表达 |
| `orphan_assets` | `render/`、`preload/`、`artwork/` 下没有清单引用的脚本、页面、样式、数据、图片、字体。路径按字典序排列，映射文件不列入 |
| `broken_refs` | `{entry, ref, reason}`。窗口的三类记录使用 `窗口名:entry`、`窗口名:preload`、`窗口名:icon`，模块使用键。目标不存在或无法作为包内常规文件读取，记 `missing_file`，未登记的依赖键记 `missing_key`。缺少必填路径时 `ref` 为 `""`。按 `(entry, ref, reason)` 去重排序 |
| `sri_failures` | `{entry, file, reason}`。存在的文件声明了受支持的摘要前缀（`sha256-`、`sha384-`、`sha512-`），内容摘要不同记 `mismatch`。入口、预加载和 `eager: true` 的模块还必须使用强摘要，未声明合法的 `sha384-` 或 `sha512-` 记 `weak_or_missing_sri`。按 `(entry, reason, file)` 去重排序 |
| `import_cycles` | 模块依赖图中的全部简单有向环，最小键起始并在末尾重复该键，按键逐项字典序排列 |
| `secret_findings` | 递归审计发布脚本最后一条源码映射声明，支持本地外链、内联与 v3 分段映射。逐张平面映射或分段子图，以源码行最早的生成映射点报告 `{gen_file, gen_line, gen_col, orig_source, orig_line, kind}`。原文件名含映射中的源码根路径，所有坐标从一开始。无映射位置的凭据不报告。同一坐标和来源的重复项去除，按 `(gen_file, gen_line, gen_col, kind, orig_source, orig_line)` 排序 |

凭据类别包含 `aws_key`、`github_token`、`stripe_key`、`private_key` 和以 `desk_demo_` 开头、后接至少 16 位小写字母或数字的测试用 `desktop_ticket`。报告只包含位置与类别。

## 性能

`bench` 生成并净化批量窗口配置，同时构建并审计临时渲染包。输出 `{ok, windows, modules, findings, elapsed_sec}`。整个进程耗时上限为 0.45 秒，峰值驻留内存上限为 180 MiB。
