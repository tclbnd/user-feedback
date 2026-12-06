# ngxroute — Nginx location 优先级、rewrite 标志与 try_files 内部重定向求值引擎

纯 Python 3.9+ 标准库实现，按 nginx 官方文档 `ngx_http_core_module`（`location`、`try_files`）与 `ngx_http_rewrite_module`（`rewrite`、`return`）的语义离线模拟单个 `server` 块的请求路由。正则使用 Python `re` 语法。

## CLI 契约

```bash
python3 -B ngxroute_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或配置不满足 Schema 时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。

## 输入 Schema

顶层含非空字符串 `name`、`server` 对象与非空列表 `operations`（每项 `{"op": "route", "uri": str}`，`uri` 为原始请求目标，可带 `?查询串`）。

`server`：
- `locations`：按声明顺序排列的 `Location` 列表；`files`、`dirs`：磁盘上存在的文件与目录（目录以 `/` 结尾），绝对路径，默认 `[]`。
- `Location`：`{"match": "="|"^~"|"~"|"~*"|"", "path": str, "rewrites": [[regex, replacement, flag]], "try_files": [str], "return": code|[code, text]}`，除 `path` 外均可省略，`match` 默认 `""`（普通前缀）。
- `path` 以 `@` 开头为命名 location（不得带 `match`，不参与 URI 匹配）；前缀与精确匹配的 `path` 必须以 `/` 开头；`~`/`~*` 的 `path` 为正则。
- `flag` 取 `"last"`、`"break"`、`"redirect"`、`"permanent"` 或 `null`；`replacement` 支持 `$1`..`$9`，以 `http://`/`https://` 开头时视为外部重定向。
- `try_files` 至少两项，前面各项可含 `$uri`，以 `/` 结尾的项探查 `dirs`、否则探查 `files`；末项为 `=NNN`、`@命名` 或以 `/` 开头的 URI。
- 同类重复的 location、无法编译的正则、引用不存在的命名 location、`return` 状态码不在 `100..599` 均为 Schema 错误。

## 求值约定

- 请求路径先做百分号解码与规范化（合并连续斜杠、处理 `.` 与 `..`），非法编码或越过根目录返回 `400`。
- 内部重定向（`last` 重启匹配、URI 改变后的重新匹配、`try_files` 兜底跳转）最多允许 `10` 次，超过即返回 `500`。
- location 内没有 `try_files` 时：路径在 `files` 中返回 `200`，否则 `404`；没有任何 location 命中返回 `404`。
- `return` 视为写在同一 location 全部 `rewrite` 之后；使用 `301/302/303/307/308` 且带文本时，文本作为 `redirect`。

## 输出

每条 `route` 结果：`{"op": "route", "status": int, "location": str|null, "uri": str|null, "args": str, "file": str|null, "redirect": str|null, "internal_redirects": int}`。
- `location` 为最终处理请求的 location 标签：带修饰符时为 `"<match> <path>"`（如 `"^~ /static/"`），否则为 `path` 本身；`400` 时 `location` 与 `uri` 为 `null`。
- `uri` 为最终内部路径，`args` 为最终查询串（不含 `?`），`file` 为命中的文件或目录，`redirect` 为外部跳转目标（含查询串）。
