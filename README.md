# tusupload · tus 1.0.0 可续传上传服务端回放

按 tus Resumable Upload Protocol 1.0.0 核心协议与 Creation、Creation With Upload、Expiration、Checksum、Termination、Concatenation 扩展回放 HTTP 请求，支持 `X-HTTP-Method-Override`，路由前缀为 `/files`，默认值以本仓库为准。

## 命令行

```bash
python3 -B tusupload_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空 `name`、非空 `requests`，可选 `server: {max_size: 1048576, expiration: null}`：`max_size` 为正整数字节，`expiration` 为正整数秒或 `null`。
- `requests[i]` 为 `{at, method, path, headers: {}, body: "", hold: 0}`：`at` 为单调不减的非负整数秒；`headers` 键值均为字符串，名称不区分大小写且不得重名；`body` 按 UTF-8 字节计长；`hold` 为非负整数秒，成功的 PATCH 在 `[at, at+hold)` 内占用该上传。
- 创建成功的上传依次分配 `/files/1`、`/files/2`……；`Upload-Concat` 的 final 引用可写路径或 http(s) 绝对 URL。

## 口径

- 校验算法支持 `sha1`、`sha256`、`md5`，`Upload-Checksum` 同样作用于 POST 携带的首块。
- `Upload-Metadata` 的值须能解码为 UTF-8 文本，省略值记为 `null`。
- 设置 `expiration` 时，未完成的上传在最近一次成功写入（创建或 PATCH）的 `at` 加 `expiration` 秒到期，到期时刻起视为过期；已完成的上传不过期。
- 占用期内同一上传的 PATCH、DELETE 返回 `423`；final 上传只能由已完成的 partial 拼接，且不得带 `Upload-Length`。
- 多项错误并存时依次取 `412`、`404`/`405`、`410`、`423`、`403`、`415`、`400`、`409`、`413`、`460` 中的首个，返回错误的请求不改变任何状态。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, responses, uploads}`，无效时后两项为 `null`。
- `responses[i]` 为 `{status, location, offset, length, defer, expires, concat}`。成功的 POST（201）、HEAD（200）、PATCH（204）填写该上传处理后的状态：`location` 仅 201 填写，`length` 未知时为 `null` 且 `defer` 为 `true`，`expires` 为到期秒数或 `null`，`concat` 为 `partial`、`final;<路径 ...>` 或 `null`。其余响应（含 OPTIONS 的 `204`）只填 `status`。
- `uploads` 按创建顺序列出未删除的上传 `{id, offset, length, data, concat, metadata}`，`id` 为路径，`data` 为已收字节的 UTF-8 文本。
