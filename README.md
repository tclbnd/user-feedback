# httpsig

`httpsig` 是服务端 HTTP 报文签名校验工具，基于 Python 3.9 标准库，严格遵循 **RFC 9421（HTTP Message Signatures）** 与 **RFC 8941（Structured Field Values）**，支持请求与响应报文的 `hmac-sha256` 签名校验。

在原型（仅单标签、普通请求头与 `@method`）基础上，当前实现已覆盖：

- **多标签并存**：`Signature-Input` / `Signature` 按 RFC 8941 字典解析，支持同一字段内逗号分隔的多个标签，也支持多个同名头部行合并；可用 `labels` 选择待校验标签，各标签独立出结果、故障隔离。
- **请求与响应签名**：用例含 `response` 时目标报文为响应，签名头从响应读取；响应中的 `@status` 与 `;req` 组件可覆盖关联请求的状态/头部。
- **派生组件**：`@method`、`@target-uri`、`@authority`、`@path`、`@query`、`@query-param";name="..."`、`@status`；目标 URI 按 RFC 3986 规范化（scheme/host 小写、去除默认端口），重复头字段按 RFC 9421 去 OWS 后以 `, ` 拼接。
- **字段参数修饰**：头部组件支持 `;sf`（按 RFC 8941 解析并规范化序列化后作为基串值）、`;req`（响应签名中取关联请求头），派生组件 `@query-param` 支持 `;name`。
- **元数据与安全校验**：`keyid` 必须存在于密钥表；`alg` 仅允许 `hmac-sha256` 且需与密钥配置一致；提供 `now` 时强制 `created <= now < expires` 时间窗（含边界）；HMAC 以 `hmac.compare_digest` 常量时间比较；结构/语法错误与逐标签错误分别通过顶层 `error` 与 `results[*].error` 输出。

## 目录结构

`sigcheck.py`（CLI 入口）、`httpsig/__init__.py`、`httpsig/verifier.py`（RFC 9421 基串构造与多标签验签）、`httpsig/sf.py`（RFC 8941 解析器与规范化序列化器）、`fixtures/`（`webhook_post.json` 单标签请求、`payment_callback.json` 双标签请求、`response_signed.json` 双标签响应）、`tests/test_httpsig.py`（49 个用例）。

## 输入 JSON 格式

CLI 接受一个或多个 JSON 用例文件，每个文件为一个对象：

```json
{
  "name": "webhook_post",
  "now": 1700000050,
  "keys": {"gw-hmac-1": {"alg": "hmac-sha256", "secret_b64": "dGVzdC1zZWNyZXQta2V5LTAx"}},
  "request": {
    "method": "POST",
    "url": "https://api.example.com/v1/webhooks?env=prod",
    "headers": [
      ["Host", "api.example.com"],
      ["Content-Type", "application/json"],
      ["Signature-Input", "sig1=(\"@method\" \"content-type\");created=1700000000;keyid=\"gw-hmac-1\""],
      ["Signature", "sig1=:...:"]
    ]
  }
}
```

- `name`（可选）：用例名，缺省取文件名（不含扩展名）。
- `now`（可选）：整数 Unix 秒时间戳，提供时校验签名时间窗口（`created <= now` 且 `now < expires`）。
- `keys`：密钥表，键为 `keyid`，值为 `{"alg": "hmac-sha256", "secret_b64": "<Base64密钥>"}`（`alg` 缺省为 `"hmac-sha256"`）。
- `request`：请求报文，含 `method`、`url`（完整 URI 或配合 `scheme`/`Host` 的相对路径，`scheme` 缺省为 `https`）、`headers`（`[[name, value], ...]` 或 `{name: value | [values...]}`，同名条目按出现顺序保留），可选 `trailers`。
- `response`（可选）：存在时目标报文为响应（`request` 为关联请求），含整数 `status`、`headers`（可选 `trailers`）；响应的 `headers` 中携带 `Signature-Input` / `Signature`，组件 `"@status"` 取响应状态，头部组件加 `;req` 可改取 `request` 中的同名头。
- `labels`（可选）：需校验的签名标签数组；省略时校验目标报文中出现的所有签名标签（按 `Signature-Input` 中的顺序）。

## 签名基串构造约定

对每个标签，按 `Signature-Input` 内层列表中的组件顺序逐行生成：

```
"<component-identifier>": <component-value>
...
"@signature-params": (<covered components>);<signature parameters>
```

其中组件标识符保留参数的 RFC 8941 规范化形式（如 `"@query-param";name="memo"`、`"content-digest";sf`）；末行 `@signature-params` 的值为该标签内层列表连同其参数的规范化序列化结果。各行以单个 `\n` 连接、无末尾换行，再以密钥对基串做 HMAC-SHA256，与 `Signature` 中 RFC 8941 字节序列（标准 Base64）常量时间比较。

## 运行测试

```bash
python3 -B -m unittest discover -s tests -v
```

测试内置独立的行级签名器，覆盖三个 fixture 的精确基串向量、响应签名、全部派生组件、`;sf`/`;req`/`;name` 修饰、多标签（同行/多行）与标签过滤、时间窗边界、未知 keyid、算法不一致/不支持、密钥错误、报文与签名篡改、RFC 8941 解析及 CLI 契约。

## CLI 与输出契约

```bash
python3 -B sigcheck.py fixtures/webhook_post.json [more_cases.json ...]
```

向标准输出打印 JSON 数组，每个输入文件对应一个对象：

```json
[{
  "name": "webhook_post", "target": "request", "valid": true, "error": null,
  "results": [
    {"label": "sig1", "valid": true, "keyid": "gw-hmac-1", "alg": "hmac-sha256", "signature_base": "...", "error": null}
  ]
}]
```

- `target` 为 `"request"` 或 `"response"`；仅当无顶层错误、至少存在一条结果且全部 `results[*].valid` 为 `true` 时，顶层 `valid` 为 `true`。
- 标签通过时 `valid` 为 `true`、`error` 为 `null`，并输出 `keyid`、`alg` 与 `signature_base`；失败时 `valid` 为 `false` 且 `error` 为非空说明。
