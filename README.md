# trafficmesh — 零依赖真并发多上游在线灰度切流、优雅排空与金丝雀自动回滚网关引擎

## 概览

`trafficmesh` 是纯 Node.js ESM（仅使用内置 `node:http` 与标准库，零第三方依赖）实现的本地真实并发多上游 HTTP/1.1 路由代理网关与编排引擎，支持多版本权重动态切流、在途长请求零丢包优雅排空（Graceful Drain）、基于滑动窗口错误率的金丝雀自动熔断回滚以及读写幂等重试边界保护。

## 运行与测试

```bash
node bin/trafficmesh.mjs simulate <scenario.json>
node bin/trafficmesh.mjs bench
node --test tests/test_basic.mjs
```

## 场景配置协议（`<scenario.json>`）

输入为 JSON 对象，支持字段如下：
- `upstreams`（必填非空数组）：每项 `{"id":"v1-a","version":"v1","delayMs":5,"failRate":0.0,"failOnFirst":false}`
  - `id`：非空唯一字符串；`version`：非空版本名；`delayMs`：非负整数（`0..2000`）；`failRate`：区间 `[0, 1]` 浮点数；`failOnFirst`（可选布尔，默认 `false`）：若为 `true` 则该上游收到的前 `failCount`（默认 `1`）个请求返回 `503`，之后恢复 `200`；
- `weights`（必填非空对象）：映射 `version -> weight`（非负有限数，总和须严格 `> 0`，且所有正权重版本必须在 `upstreams` 中存在对应实例）；
- `rollback`（可选对象）：`{"canaryVersion":"v2","minSamples":8,"errorRateThreshold":0.25}`（`minSamples >= 1`，`0 < errorRateThreshold <= 1`）；
- `requests`（必填正整数 `1..2000`）：发起的真实并发 HTTP 请求总数；
- `concurrency`（必填正整数 `1..64`）：并发客户端工作协程数；
- `method`（可选字符串，`"GET"` 或 `"POST"`，默认 `"GET"`）；
- `phases`（可选动作数组）：在已完成请求数达到 `atRequest` 时触发在线控制面事件：
  - `{"atRequest":K,"action":"set_weights","weights":{...}}`：热切版本权重；
  - `{"atRequest":K,"action":"drain","upstreamId":"v1-a"}`：对指定上游执行优雅排空（立即停止分发新流量，等待其在途请求全部完成后再关闭监听）；
  - `{"atRequest":K,"action":"inject_fault","upstreamId":"v2-a","failRate":1.0}`：动态向指定上游注入故障。

## 核心治理语义规范

1. **真实多上游回环 HTTP 代理**：
   - 每个 `upstream` 须在本地 `127.0.0.1:0` 上启动真实 `node:http` 服务器，代理网关同样监听本地 `127.0.0.1:0`；客户端通过真实 `http.request` 并发访问网关，运行结束后所有服务器必须干净关闭，无悬挂句柄。
2. **零丢包动态切流与优雅排空（Graceful Drain）**：
   - 触发 `drain(upstreamId)` 后，网关必须立即将该节点标记为不可调度新请求，同时保留其底层服务运行直至其 `inFlight == 0` 才调用关闭；
   - 整个排空与切流过程中，已进入在途的请求必须全部正常返回（`dropped == 0`），且在 `drain` 标记生效之后发往网关的新请求计数 `post_drain_routed == 0`。
3. **金丝雀滑动窗口自动熔断与回滚**：
   - 当配置 `rollback` 时，网关对发往 `canaryVersion` 的响应维护窗口统计（总样本与 5xx 失败数）；一旦样本数达到 `minSamples` 且错误率 `>= errorRateThreshold`，立即触发自动回滚：将 `canaryVersion` 权重清零，把全部流量回切至稳定版本（剩余可用版本按原比例或均分），并标记 `rolled_back: true`。
4. **读写幂等重试边界**：
   - 幂等 `GET` 请求遭遇上游 `503` 或连接错误时，网关须自动选择另一台健康上游重试最多 `1` 次，重试成功则向客户端透明返回 `200` 并累加 `retried_recovered`；
   - 非幂等 `POST` 请求遭遇上游 `503` 时**严禁自动重试**，必须直接将 `503` 透传给客户端，确保上游总执行次数精确等于客户端发起的 `POST` 请求次数（`post_no_dup == true`）。

## 命令行输出与错误处理

1. `node bin/trafficmesh.mjs simulate <scenario.json>` 成功退出码 `0` 输出单行 JSON：
   `{"op":"simulate","ok":true,"total_requests":R,"succeeded":S,"failed_5xx":F,"dropped":D,"retried_recovered":RR,"rolled_back":RB,"drained_cleanly":DC,"post_drain_routed":PDR,"upstream_hits":{...},"version_hits":{...},"checksum":"<16hex>"}`
2. `node bin/trafficmesh.mjs bench` 成功退出码 `0` 输出单行 JSON：
   `{"ok":true,"total_requests":400,"dropped":0,"rolled_back":true,"drained_cleanly":true,"post_no_dup":true,"retried_recovered":RR,"checksum":"<16hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`total_requests == 400`、`dropped == 0`、`rolled_back == true`、`drained_cleanly == true`、`post_no_dup == true`、`retried_recovered >= 1`、`seconds <= 0.65`、峰值 RSS `<= 128 MiB`。
3. 任何非法参数、多余参数、缺失文件、非法 JSON、非法权重或未知指令：退出码 `1`，向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。
