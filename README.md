# dockerfile — Dockerfile 多阶段构建解析与安全审计引擎

纯 Python 3.9+ 标准库实现的 Dockerfile 语法解析器（支持解析器指令、多阶段作用域变量展开）与容器安全/最佳实践审计工具。

## CLI 契约

```bash
python3 -B dockerfile_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {"op": "parse", "dockerfile": "FROM python:3.11-slim AS builder\n...", "build_args": {"VER": "3.12"}},
    {"op": "audit", "dockerfile": "...", "build_args": {}}
  ]
}
```

- `name` 为非空字符串，`operations` 为非空列表。
- `op` 为 `"parse"` 或 `"audit"`；`dockerfile` 为字符串；`build_args` 可选 `dict[str, str]`（默认 `{}`）。

## Dockerfile 解析规范

- **解析器指令**：仅文件顶部连续的 `# key=value` 行有效（遇空行、普通注释或构建指令即终止）；支持 `escape=\` 与 `escape=\``（控制续行符与变量转义符），重复声明或非法 `escape` 值报错。
- **续行与注释**：行尾 `<escape>`（允许尾随空白）连接后续行，续行中间穿插的空行与 `#` 注释行自动忽略。
- **作用域与变量展开**：
  - 首个 `FROM` 前的 `ARG` 属全局作用域，可用于 `FROM` 镜像引用；进入新 `FROM` 阶段后全局 `ARG` 默认不可见，需在阶段内重新声明 `ARG <name>` 才引入全局值（或覆盖默认值）；
  - 同阶段内 `ENV` 优先级高于同名 `ARG`；当阶段 `FROM <prev_stage>` 继承同文件前序阶段时，继承其 `ENV` 与 `USER`；
  - 支持 `$VAR`、`${VAR}`、`${VAR:-def}`、`${VAR-def}`、`${VAR:+alt}`、`${VAR+alt}` 以及 `<escape>$` 转义字面 `$`（JSON Exec 数组形式 `["cmd", ...]` 不做变量替换）。
- **多阶段校验**：至少包含 1 条 `FROM`；`AS <alias>` 阶段名大小写无关且不得重复；`COPY --from=<ref>` 若为数字索引或前序阶段名则校验不能越界或引用自身及后续阶段。

## 安全与最佳实践审计规范（`op: "audit"`）

先执行 `parse`；解析失败返回 `ok: false, error_code`。否则检测并按 `(code, stage_index, detail)` 去重升序输出 `issues`：
- `LATEST_TAG`：外部基础镜像（非 `scratch`、非前序阶段名）未固定 digest（`@sha256:...`）且缺少 tag 或使用 `:latest`；
- `RUN_AS_ROOT`：最终阶段有效 `USER` 未设置或为 `root` / `0`（含 `0:...`、`root:...`）；
- `SECRET_IN_ENV_OR_ARG`：`ENV` 或 `ARG` 键名包含 `PASSWORD`/`SECRET`/`TOKEN`/`API_KEY`/`PRIVATE_KEY`（大小写无关）且声明了非空字面默认值；
- `ADD_FOR_LOCAL_FILE`：`ADD` 源路径非 HTTP(S) URL 且非 `.tar`/`.tar.gz`/`.tgz`/`.tar.bz2`/`.tar.xz` 压缩包；
- `UNUSED_STAGE`：既非最终阶段、又未被最终阶段经 `FROM` 或 `COPY --from=` 直接或间接依赖的阶段；
- `UNPINNED_APT_CACHE`：`RUN` 指令含 `apt-get install` 但同一指令未清理 `/var/lib/apt/lists`。

## 输出契约

- `parse`：`{"op": "parse", "ok": bool, "error_code": str|None, "escape": str, "stages": [{"index": int, "alias": str|None, "base_image": str, "env": dict, "user": str|None, "instructions": [{"cmd": str, "args": str|list, "exec_form": bool}]}]}`
- `audit`：`{"op": "audit", "ok": issue_count == 0, "error_code": str|None, "stage_count": int, "issue_count": int, "issues": [{"code": str, "stage_index": int, "detail": str}]}`
