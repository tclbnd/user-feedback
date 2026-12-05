# vfsguard：代码智能体沙箱的 OverlayFS 事务层与路径逃逸门控

纯 Python 3.9+ 标准库实现。合并视图遵循 Linux 内核文档 *Overlay Filesystem*（`Documentation/filesystems/overlayfs.rst`）的 upper/lower、copy-up、whiteout 与 opaque 目录语义；路径解析遵循 `path_resolution(7)`，符号链接跟随上限取 Linux `MAXSYMLINKS`（40）。

## CLI 契约

```bash
python3 -B vfsguard_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema 时该报告 `valid: false`、`error` 非空、`results: null`，整体退出码 `1`；全部合法退出码 `0`。单个操作失败不属于 Schema 错误，只体现在该条结果的 `ok: false`。

## 输入 Schema

- 顶层：非空字符串 `name`；`lower`：只读下层条目列表，默认 `[]`；`ops`：操作列表，可为空。
- 下层条目 `{"path", "type": "file"|"dir"|"symlink", "content": str, "target": str}`：`path` 为以 `/` 开头、不含空段、`.`、`..` 的规范路径且不重复；`file` 的 `content` 默认 `""`；`symlink` 的 `target` 为非空字符串；未列出的祖先自动视为目录，祖先被声明为非目录属于 Schema 错误。
- 操作的 `path` 均为以 `/` 开头的字符串，`/` 即沙箱根：`read`、`list`、`stat`（可选 `follow: bool`，默认 `true`）、`write`（`content: str`）、`mkdir`、`symlink`（`target`: 非空字符串）、`delete`（可选 `recursive: bool`，默认 `false`）；`commit` 与 `rollback` 不带路径。

## 语义约定

- 写入只发生在可写上层，改写下层文件时 copy-up。删除的路径在下层存在同名条目时必须留下 whiteout；之后在同一路径新建文件或符号链接清除 whiteout，新建目录则得到 opaque 目录，下层同名目录内容不再可见。上层非目录条目整体遮蔽下层同名条目及其子树。
- 路径逐分量解析：中间分量的符号链接总是跟随；末分量在 `read`、`list`、`write`、`stat`（`follow: true`）中跟随，在 `mkdir`、`symlink`、`delete`、`stat`（`follow: false`）中不跟随。绝对目标从沙箱根开始，相对目标相对链接所在目录；`..` 作用于已解析出的实际目录。
- 任一解析步骤越过沙箱根报 `PATH_ESCAPE`；单次解析跟随符号链接超过 40 次报 `SYMLINK_LOOP`。`write` 的末分量为悬空符号链接时在链接目标处创建文件。
- 冲突与失败：对目录 `read`/`write` 报 `IS_DIR`；中间分量或 `list` 对象不是目录报 `NOT_DIR`；`mkdir`/`symlink` 的路径在合并视图中已存在报 `EXISTS`；非空目录未带 `recursive` 删除报 `NOT_EMPTY`；删除根目录报 `BUSY`；对象不存在报 `NOT_FOUND`。失败的操作不改变任何状态。
- 事务：初始检查点为空上层。`commit` 输出自上一检查点以来合并视图的变更清单，并以当前状态为新检查点（不合并层）；`rollback` 输出同样的清单，然后把上层、whiteout 与 opaque 标记恢复到上一检查点。

## 输出与错误码

- 每条结果含 `op`、`path`（`commit`/`rollback` 为 `null`）、`ok`、`error_code`（成功为 `null`）；成功时附加：`read` → `content`、`layer`（`"upper"`|`"lower"`）；`list` → `entries`：`[{"name", "type"}]`，按名称 Unicode 码点升序；`stat` → `resolved`（解析后的规范绝对路径）、`type`；`commit`/`rollback` → `changes`。
- `changes` 项为 `{"path", "change", "type"}`：`change` 取 `added`、`deleted`、`modified`（同类型的文件内容或链接目标变化）、`replaced`（类型变化）；`type` 为变更后类型，`deleted` 取变更前类型；目录仅子项变化时不单列；按路径分量序列逐段比较的 Unicode 码点升序排列。
- 错误码：`NOT_FOUND`、`NOT_DIR`、`IS_DIR`、`EXISTS`、`NOT_EMPTY`、`BUSY`、`PATH_ESCAPE`、`SYMLINK_LOOP`。
