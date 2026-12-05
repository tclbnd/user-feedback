# patchapply · Unified Diff 工作区补丁

纯 Python 3.9+。依据 GNU diffutils 手册的 Unified Format、Incomplete Lines 两节和 git-diff 的扩展头说明。

## 命令行

```bash
python3 -B patchapply_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 按参数顺序输出 JSON 数组。无参数打印用法并退出 `2`，文件不可读、JSON 或 Schema 错误退出 `1`，其余退出 `0`。

## 输入

- 顶层含非空字符串 `name`、`files`（非空路径到内容字符串的对象）、`patch`（LF 分行的字符串）、`options`（对象，默认 `{}`）。`options.max_fuzz` 为非负整数，默认 `2`。
- 文件段使用 `---` 和 `+++` 头，可带 `diff --git` 和扩展头。首段前文本忽略。头部路径截到首个制表符并去掉 `a/`、`b/` 前缀。`/dev/null` 表示该侧缺失。`rename from`、`rename to` 可单独描述无 hunk 的重命名。
- Hunk 头为 `@@ -a[,b] +c[,d] @@[ 节标题]`，计数缺省为 `1`。正文及 `\ No newline at end of file` 标记按手册处理，标记归属紧邻前一行的一侧或上下文的两侧。

## 应用约定

- `base` 为旧起点的零基行下标（`b=0` 时为 `a`）加前序 hunk 的 `Σ(新行数−旧行数)`。搜索中心再加上一 hunk 的 `offset`（首个为 `0`），半径为 `max_fuzz`。非空旧侧取唯一最近的完全匹配，空旧侧直接插入。
- `offset = 实际位置 − base`。仅含 CRLF 换行的原文件保留 CRLF，其余及新建文件使用 LF。文件尾换行状态服从 hunk 对应侧标记，删除后的内容须为空。
- 格式错误优先报 `MALFORMED_PATCH`。应用错误包括 `HUNK_FAILED`、`AMBIGUOUS_HUNK`、`FILE_EXISTS`、`FILE_NOT_FOUND`、`PATH_CONFLICT`。同一补丁的文件段不得重复涉及任一路径，任一失败回滚全部改动。

## 输出

- 每份报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`applied: bool|null`、`error_code: str|null`、`failed_at`、`files`、`hunks`。无效输入的 `error` 为说明，后五项为 `null`。
- 成功时 `applied=true`、`error_code` 与 `failed_at` 为 `null`，`files` 为完整工作区。`hunks` 按补丁顺序输出 `{path: str, hunk: int, offset: int}`，`hunk` 从每段的 `1` 起算。
- 应用失败时 `applied=false`、`files` 等于原输入、`hunks=[]`。`failed_at` 为 `{path: str, hunk: int|null}`，格式错误时为 `null`，文件级错误的 `hunk` 为 `null`。`path` 取目标路径（删除取原路径），`files` 按路径升序。
