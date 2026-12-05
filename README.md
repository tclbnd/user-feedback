# oauthpkce — OAuth 2.0 授权码流与 PKCE 状态机

纯 Python 3.9+ 标准库实现，遵循 RFC 6749（OAuth 2.0，含 §4.1.2 与 §10.5 授权码重放处理）、RFC 7636（PKCE）、RFC 7009（Token Revocation）、RFC 7662（Token Introspection）与 OAuth 2.0 Security BCP 的 refresh token 旋转要求。

## 运行入口

```bash
python3 -B oauthpkce_check.py fixtures/basic_oauth.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并返回退出码 `2`；全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。
- stdout 输出 JSON 数组，每个文件对应 `{"file": "<文件名>", "name": "<用例名>", "valid": bool, "results": [...]|null, "error": null|"<错误信息>"}`。

## 模块导出

`oauthpkce` 包导出 `OAuthSchemaError(ValueError)`（客户端配置、TTL 或事件 Schema 违规时抛出）、`OAuthServer(clients, config=None)`、`replay_flow(clients, events, config=None)`（返回事件结果数组）与 `evaluate_case(payload)`。

## 配置 Schema

- `clients`：非空列表，每项含 `client_id`（非空无空白、不重复）、`client_type`（`"public"`/`"confidential"`）、`client_secret`（confidential 必填非空字符串，public 省略或 `null`）、`redirect_uris`（非空无重复的合法 URI 列表，不含片段）、`allowed_scopes`（非空无重复 scope 列表）、`require_pkce`（可选 bool，默认 public 为 `true`、confidential 为 `false`）、`allow_plain_pkce`（可选 bool，默认 `false`）。
- `config`：可选，禁止未知键；`code_ttl` 默认 `60`、`access_ttl` 默认 `300`、`refresh_ttl` 默认 `3600`，均为正整数（拒绝 `bool`）。
- 事件中 `now` 为严格整数；`now >= 签发时刻 + ttl` 视为过期。scope 字符串按 ASCII 空格切分并保序去重。

## 事件与输出

- `authorize`：必填 `now`、`client_id`、`redirect_uri`、`scope`、`user_id`，可选 `state`、`code_challenge`、`code_challenge_method`（`S256`/`plain`）。成功返回 `{"ok": true, "code": "code_<n>", "expires_at": int, "scopes": [...], "state": str|null}`；失败返回 `{"ok": false, "error": E}`，`E` 取 `invalid_client`、`invalid_redirect_uri`、`invalid_scope`、`invalid_request`。
- `token`：必填 `now`、`grant_type`（`authorization_code`/`refresh_token`）、`client_id`，可选 `client_secret`；授权码模式另需 `code`、`redirect_uri`，可选 `code_verifier`；刷新模式需 `refresh_token`，可选 `scope`（须为原授权范围的子集）。
  - 成功返回 `{"ok": true, "access_token": "at_<t>", "refresh_token": "rt_<t>", "token_type": "Bearer", "expires_in": access_ttl, "scopes": [...]}`。
  - 客户端认证失败返回 `{"ok": false, "error": "invalid_client"}`；其余失败返回 `{"ok": false, "error": "invalid_grant"|"invalid_scope", "revoked_family": bool}`，`revoked_family` 表示本次是否因重放而吊销整个令牌族。
- `introspect`：必填 `now`、`token`。有效令牌返回 `{"active": true, "token_type": "access_token"|"refresh_token", "client_id", "user_id", "scopes", "exp"}`，否则仅返回 `{"active": false}`。
- `revoke`：必填 `now`、`client_id`、`token`，可选 `client_secret`；认证失败返回 `{"ok": false, "error": "invalid_client"}`，否则返回 `{"ok": true, "revoked": bool}`（未知或非本客户端的令牌为 `false`）。
- 编号：授权码 `code_<n>` 与令牌族 `fam_<n>` 的 `n`、令牌序号 `t` 均从 `1` 起全局递增。

## 用例格式

顶层含非空字符串 `name` 与非空列表 `operations`，每项 `{"op": "replay", "clients": [...], "config": {...}（可选）, "events": [{"action": ..., ...}]}`，返回 `{"op": "replay", "events": [...]}`。
