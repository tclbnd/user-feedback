# sshauthz — OpenSSH `authorized_keys` 策略解析与登录鉴权审计引擎

## 运行入口

```bash
python3 -B sshauthz_check.py fixtures/basic_sshauthz.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`sshauthz` 包需导出：
- `SshAuthzError(ValueError)`：`authorized_keys` 语法、选项格式、日期或请求 Schema 违规时抛出。
- `parse_authorized_keys(text)`：解析全部非空非注释条目并返回规范化策略记录列表。
- `evaluate_login(text, request)`：基于解析结果对单次 SSH 登录请求执行策略匹配与权限裁决。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 规范细节

### 1. 行结构与 Key 校验（`sshd(8)`）
- 统一按 `\r\n` / `\n` 切行，跳过空白行和去除前导空白后以 `#` 开头的注释行。
- 每条记录格式为：`[options ]<keytype> <base64-key>[ <comment>]`（空白分隔符为 ASCII 空格/制表符）。
- 允许的 `keytype`：`ssh-ed25519`, `ssh-rsa`, `ecdsa-sha2-nistp256`, `ecdsa-sha2-nistp384`, `ecdsa-sha2-nistp521`, `sk-ssh-ed25519@openssh.com`, `sk-ecdsa-sha2-nistp256@openssh.com`。
- `base64-key` 须为非空严格 Base64 字符串（解码后长度 `>= 1` 且仅含标准 Base64 字符集，不允许内部空白或非法填充）。
- 若行首第一个 token 不是上述合法 `keytype`，则从行首起按选项串词法解析 `options`，直到遇到**引号之外的**空白字符结束，随后紧接 `<keytype> <base64-key>[ <comment>]`。

### 2. 选项串词法与校验
- 选项由英文逗号 `,` 分隔（禁止空选项如末尾逗号、前导逗号或双逗号 `,,`；引号之外禁止空白）。
- 选项名大小写不敏感，统一规范化为小写。
- 引号值 `"..."`：必须以 `"` 起止，内部支持 `\"` 与 `\\` 两种转义，允许包含空格与逗号；禁止未闭合引号或不支持的转义（如 `\n`）。
- 支持的**布尔开关选项**（不得带 `=`）：
  - `restrict`, `cert-authority`
  - 正向能力开关：`port-forwarding`, `agent-forwarding`, `x11-forwarding`, `pty`, `user-rc`
  - 禁用能力开关：`no-port-forwarding`, `no-agent-forwarding`, `no-x11-forwarding`, `no-pty`, `no-user-rc`
- 支持的**带引号键值选项**（必须为 `name="value"` 形式）：
  - `command`：强制执行命令（单行内不可重复出现）。
  - `expiry-time`：到期时间（单行内不可重复出现），格式须为 `YYYYMMDD`、`YYYYMMDDHHMM` 或 `YYYYMMDDHHMMSS`，末尾可选 `Z`（统一按 UTC 解析，缺省时分秒补 `00`；须为有效公历日期，规范化为 `YYYY-MM-DDTHH:MM:SSZ`）。
  - `from`：非空逗号分隔的来源模式列表（每项非空，不允许空项）；单行允许出现多次 `from`，登录时须同时满足全部 `from` 列表（逻辑 AND）。
  - `environment`：格式须为 `NAME=VALUE`，其中 `NAME` 匹配 `^[A-Za-z_][A-Za-z0-9_]*$`；多次出现时按顺序合并为字典（同名后者覆盖前者）。
  - `permitopen`：格式须为 `host:port` 或 `[ipv6]:port`，`host` 非空无空白（若为 IPv6 必须方括号包裹），`port` 为 `1..65535` 严格十进制整数（无前导零）或 `"*"`；多次出现按顺序累加列表（规范化 `host` 小写，IPv6 压缩表示）。
  - `principals`：非空逗号分隔的主体名列表（不可含空项，保序去重累加）。
- 未知选项名或格式错误一律抛 `SshAuthzError`。

### 3. 能力标志与 `restrict` 计算规则
每条记录计算 5 项能力布尔值 `{port_forwarding, agent_forwarding, x11_forwarding, pty, user_rc}`：
1. 若存在 `restrict`，5 项初始全部置 `false`；否则全部置 `true`。
2. 凡显式出现正向开关（如 `pty`、`port-forwarding` 等），对应项置 `true`。
3. 凡显式出现禁用开关（如 `no-pty`、`no-port-forwarding` 等），对应项置 `false`（安全单调，`no-*` 优先于正向开关）。

### 4. `from` 来源模式匹配规则（`ssh_config(5)` PATTERNS）
- 对某条记录的每一个 `from` 模式列表，逐项检查客户端 `(source_ip, source_host)`：
  - 以 `!` 开头的模式为否定模式（去掉 `!` 后须非空），其余为肯定模式。
  - **单条模式匹配方法**：
    - 若去掉 `!` 后可被解析为合法 IPv4/IPv6 地址或 CIDR 网段（`ipaddress.ip_network(pat, strict=False)` 且含 `.` 或 `:` 且不含 `*`/`?`）：须将 `source_ip` 解析为 `ip_address`，仅当 `ip.version == net.version` 且 `ip in net` 时命中（不自动解包 IPv4-mapped IPv6）。
    - 否则视为通配符模式（支持 `*` 与 `?`，不区分大小写）：对 `source_ip` 字符串或（若提供了非空 `source_host`）`source_host` 字符串执行完整匹配（`fnmatchcase` 比较小写串，但注意方括号 `[` `]` 在 OpenSSH 通配中按字面字符处理，不作字符类！）。
  - **列表裁决**：若命中任意否定模式则该列表直接失败（一票否决）；否则**必须至少命中一个肯定模式**才算通过（仅含否定模式的列表永远返回 `false`）。
- 若记录未配置任何 `from`，则来源检查直接通过。

### 5. 登录鉴权评估（`evaluate_login`）
- `request` 必填字段：`keytype`（合法字符串）、`key_base64`（非空字符串）、`source_ip`（合法 IPv4/IPv6 地址字符串）、`now_utc`（严格 ISO-8601 UTC 字符串 `YYYY-MM-DDTHH:MM:SSZ`）；可选：`source_host`（字符串或 null）、`requested_command`（字符串或 null）、`requested_pty`（严格布尔，默认 `false`）、`requested_forward`（`"host:port"` / `"[ipv6]:port"` 字符串或 null，须为具体端口 `1..65535`，不得为 `*`）。
- 匹配策略：
  1. 找出所有 `keytype` 与 `key_base64` 完全一致的记录（保持文件出现顺序）。若为空 -> `{"allowed": false, "reason": "KEY_NOT_FOUND", "matched_line": null}`。
  2. 按顺序遍历候选记录：
     - 若配置了 `expiry_time` 且 `now_utc >= expiry_time` -> 该条因 `KEY_EXPIRED` 跳过。
     - 若未通过全部 `from` 列表 -> 该条因 `SOURCE_DENIED` 跳过。
     - 否则选中该条记录（`matched_line` 为该行在文件中的 1-based 行号）并放行！
  3. 若全部候选记录均被跳过：只要存在至少一条未过期但因 `SOURCE_DENIED` 被拒的记录，返回 `{"allowed": false, "reason": "SOURCE_DENIED", "matched_line": null}`；否则返回 `{"allowed": false, "reason": "KEY_EXPIRED", "matched_line": null}`。
  4. 放行结果：
     - `allowed: true`, `reason: null`, `matched_line: <1-based line>`
     - `forced_command`: `record.command is not None`
     - `effective_command`: `record.command`（若存在）否则 `request.requested_command`
     - `pty_granted`: `bool(requested_pty and record.capabilities["pty"])`
     - `forward_granted`: 若 `requested_forward is None` 则为 `null`；否则当 `record.capabilities["port_forwarding"]` 为 `true` 且（未配置 `permitopen` 或目标匹配 `permitopen` 中任意一项：`host` 忽略大小写相等且 IPv6 规范化相等，且 `permitopen.port == "*"` 或端口相等）时为 `true`，否则 `false`。
     - `environment`: 按键字母序的环境变量字典。

### 6. 用例格式
顶层含非空字符串 `name` 与非空列表 `operations`，支持：
- `{"op": "parse", "authorized_keys": str}` -> `{"op": "parse", "records": [...]}`
- `{"op": "evaluate", "authorized_keys": str, "request": {...}}` -> `{"op": "evaluate", "decision": {...}}`
