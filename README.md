# cishield

CI/CD 流水线声明配置抗表达式命令注入/供应链动作引脚/越权权限净化，以及流水线插件发布清单（`plugin-manifest.json` + 越权权限对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node cishield.mjs clean <pipeline.json>
node cishield.mjs audit <dist_dir>
node cishield.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <pipeline.json>`

输入 JSON 包含 `name`、`triggers`（字符串数组）、可选 `permissions`（字符串或对象）与 `jobs`（`{ "<jobId>": { permissions?, env?, steps: [{ id, name, uses?, run?, with? }] } }`），输出 JSON：

```json
{
  "ok": true,
  "pipeline": {},
  "ci_violations": [],
  "blocked_injection": 0,
  "blocked_supplychain": 0,
  "blocked_privilege": 0
}
```

净化规则：
- **表达式命令注入、危险管道与硬编码凭据（`blocked_injection`）**：
  - 不可信表达式上下文前缀（大小写不敏感）：`github.event.issue.`、`github.event.pull_request.title`、`github.event.pull_request.body`、`github.event.comment.`、`github.event.head_commit.message`、`github.head_ref`、`inputs.`。
  - 遍历每个 `jobs[jid]` 的每条步骤 `step`（步骤标识 `sid = step.id || "step" + index`）：
    - 若 `step.run` 为字符串：
      - 扫描所有 `${{ ... }}` 表达式：若表达式内部（忽略大小写）包含任一不可信上下文前缀，将该 `${{ ... }}` 替换为 `"$SAFE_REDACTED"`，每替换一处 `blocked_injection += 1`，记 `${jid}:${sid}:expr_injection`；
      - 按行检查 `step.run`：若某行包含危险命令执行模式（`curl ... | sh`、`curl ... | bash`、`wget ... | sh`、`wget ... | bash`、`base64 -d | sh`、`base64 -d | bash`、`eval $(` 或 ``eval ` ``，大小写不敏感），将整行替换为 `# blocked unsafe command`，每拦截一行 `blocked_injection += 1`，记 `${jid}:${sid}:unsafe_shell_pipe`。
    - 扫描 `step.with` 对象中的每个字符串值与 `jobs[jid].env` 对象中的每个字符串值：凡匹配硬编码高危凭据（`AKIA[0-9A-Z]{16}`、`gh[pousr]_[A-Za-z0-9]{20,}`、`sk_(?:live|test)_[A-Za-z0-9]{16,}`、`-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----`），将值替换为 `"***REDACTED***"`，`blocked_injection += 1`，分别记 `${jid}:${sid}:hardcoded_secret` 或 `${jid}:env:${envKey}:hardcoded_secret`。
- **供应链动作引脚与镜像摘要（`blocked_supplychain`）**：
  - 检查每个步骤的 `uses` 字符串：
    - 若以 `./` 开头：不得包含 `..` 或 `\`；违规删除 `uses` 字段，`blocked_supplychain += 1`，记 `${jid}:${sid}:unsafe_local_action`；
    - 若以 `docker://` 开头：必须以 `@sha256:<64位小写或大写十六进制>` 结尾；否则删除 `uses` 字段，`blocked_supplychain += 1`，记 `${jid}:${sid}:unpinned_docker`；
    - 其余远程动作（如 `owner/repo@ref`）：`@` 之后必须为严格 40 位十六进制 SHA（`/^[0-9a-f]{40}$/i`）；否则删除 `uses` 字段，`blocked_supplychain += 1`，记 `${jid}:${sid}:unpinned_action`。
- **最小权限与危险触发器收敛（`blocked_privilege`）**：
  - 高危权限作用域集合：`id-token`、`packages`、`security-events`、`actions`、`statuses`、`deployments`。
  - 校验顶层 `permissions`（前缀 `top`）与每个 `jobs[jid].permissions`（前缀 `jid`）：
    - 若值为 `"write-all"`，替换为 `{ "contents": "read" }`，`blocked_privilege += 1`，记 `${prefix}:write_all`；
    - 若为对象：对属于高危权限作用域的键，凡值非 `"read"` 且非 `"none"`，强制改为 `"read"`，每降级一个 `blocked_privilege += 1`，记 `${prefix}:excess_perm:${scope}`。
  - 若 `triggers` 数组包含 `"pull_request_target"`：对任意步骤，若其原始 `uses` 包含 `actions/checkout` 且 `step.with?.ref` 字符串包含 `github.event.pull_request.head`（大小写不敏感），删除 `step.with.ref`，`blocked_privilege += 1`，记 `${jid}:${sid}:pwn_request`。
- `ci_violations` 去重按字典序升序输出。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/plugin-manifest.json`、`assets/` 目录与全部 `.js`/`.mjs`/`.json`/`.yml`/`.map` 文件，输出 JSON：

```json
{
  "ok": true,
  "orphan_assets": [],
  "broken_refs": [],
  "sri_failures": [],
  "import_cycles": [],
  "secret_findings": []
}
```

`plugin-manifest.json` 结构包含：
- `runnerEntry`: `{ "file": "assets/runner.js", "integrity": "..." }`
- `allowedPermissions`: `["contents:read", "checks:write", ...]`（可选）
- `plugins`: `{ "<pid>": { "entry": "assets/...", "requiredPermissions": [...], "deps": [...], "integrity": "..." } }`
- `libs`: `{ "<lKey>": { "file": "assets/...", "isCritical": true/false, "imports": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.json`/`.yml` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `runnerEntry.file`、`plugins[*].entry`、`libs[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `runnerEntry.file`（`entry: "runnerEntry"`）、`plugins[pid].entry`、`libs[k].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `plugins[pid].deps[]` 或 `libs[k].imports[]` 中某键既不在 `plugins` 也不在 `libs` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 若顶层存在 `allowedPermissions` 数组，对每个 `plugins[pid].requiredPermissions[]` 中不在 `allowedPermissions` 里的权限 `perm`，记 `{"entry": pid, "ref": perm, "reason": "unauthorized_permission"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `runnerEntry`、所有 `plugins[pid]`（检查 `entry`）与所有 `libs[k]`（检查 `file`）：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `runnerEntry`、所有 `plugins[pid]` 及 `isCritical === true` 的 `libs[k]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：合并 `plugins`（`deps`）与 `libs`（`imports`）构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node cishield.mjs bench` 执行大规模流水线配置净化与插件发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
