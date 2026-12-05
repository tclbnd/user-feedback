# tokexch · OAuth 2.0 令牌交换

见 [RFC 8693 §1.1、§2.1、§2.2.2、§4.1、§4.4](https://datatracker.ietf.org/doc/html/rfc8693) 与 RFC 6749 §3.3、§5.2。

## 命令行

```bash
python3 -B tokexch_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

报告为按参数顺序排列的 JSON 数组。无参数打印用法并退出 `2`，全部输入合法退出 `0`，文件不可读、JSON 或 Schema 无效时退出 `1`。单次交换拒绝不改变退出码。

## 输入

- 顶层含非空字符串 `name`、对象 `policy`、非空对象 `tokens`、非空数组 `requests`。
- `policy.targets` 是非空目标列表，元素为非空字符串。`max_chain_depth` 为 1–8 的整数，默认 2。`lifetime` 为正整数秒，默认 3600。
- `tokens` 用非空字符串作 ID，保留 `issued-` 前缀。条目含非空字符串 `sub`、scope 字符串 `scope`（可为空）、非负整数秒 `iat`、`exp`（`exp > iat`）。
- 令牌可带 `act: {sub: str, act?: object}` 与 `may_act: {sub: str}`，两者默认 `null`，声明里的 `sub` 非空。
- 请求含 `subject_token: str`、`now: int`（非负秒）。可选 `actor_token: str`、`scope: str`、`audience: [str]`、`resource: [str]`，均默认 `null`。令牌 ID 非空，目标列表及其元素非空。

## 交换与输出

- 有 `actor_token` 为 `delegation`，否则为 `impersonation`。令牌有效期为 `[iat, exp)`。委托将行为方 `sub` 置于主体 `act` 外层。链内身份唯一且排除主体，长度受限。主体已有 `act` 时不能模拟。
- 请求有效性先于委托授权、目标、范围。委托范围为双方 scope 的交集，模拟取主体范围。请求可收窄，结果非空。目标须在 `targets` 中，行为方须符合主体的 `may_act`（如有）。
- 报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`results: array|null`、`issued: int|null`。输入无效时填错误，后两项为 `null`。
- `results` 按请求顺序，每项含 `mode: str`、`ok: bool`、`error: str|null`、`token: object|null`。错误枚举为 `invalid_request`、`invalid_grant`、`unauthorized_client`、`invalid_target`、`invalid_scope`。不允许的模拟或委托链为 `invalid_grant`，违反 `may_act` 为 `unauthorized_client`。

成功令牌含 `id`、`sub`、`scope`、`aud`、`act`、`iat`、`exp`，`iat = now`，`exp` 取 `now + lifetime` 与参与交换的各令牌到期时刻的最小值。scope 去重后按字典序用单空格连接，`aud` 合并两个目标列表、去重升序，无目标为 `null`。模拟的 `act` 为 `null`，签发不继承 `may_act`。

`issued` 统计签发数。成功令牌按序取名 `issued-1`、`issued-2` 等，可立即用于后续交换。
