# hpackgw

`hpackgw` 是基于 Python 3.9 标准库的 HTTP/2 服务端 HPACK 头部块解码与动态表状态网关，严格遵循 **RFC 7541（HPACK: Header Compression for HTTP/2）**。

## 目录结构

`hpack_cli.py`（CLI 入口）、`hpackgw/__init__.py`、`hpackgw/codec.py`、`fixtures/`、`tests/test_hpackgw.py`。

## 输入 JSON 契约

CLI 接受一个或多个 JSON 会话文件，每个文件描述一条 HTTP/2 连接上按序到达的头部块序列：

```json
{
  "name": "basic_request",
  "max_header_table_size": 4096,
  "frames": [
    {"hex": "828684410f7777772e6578616d706c652e636f6d"}
  ]
}
```

- `name`（可选）：用例名，缺省取文件名（不含扩展名）。
- `max_header_table_size`（可选，默认 `4096`）：初始协商动态表上限（对应 `SETTINGS_HEADER_TABLE_SIZE`）。
- `frames`：按序解码的头部块列表；每帧含十六进制字节串 `hex`（忽略空白），可选 `max_header_table_size` 表示本帧前已生效的新协议上限。

## CLI 与输出契约

```bash
python3 -B hpack_cli.py fixtures/basic_request.json [more.json ...]
```

按参数顺序向标准输出打印 JSON 数组并退出码 `0`（缺参数时退出 `2`）。每个文件对应一个对象：

```json
{
  "name": "basic_request",
  "valid": true,
  "error": null,
  "frames": [
    {
      "headers": [[":method", "GET"], [":scheme", "http"], [":path", "/"], [":authority", "www.example.com"]],
      "never_indexed": [],
      "table_size": 57,
      "max_table_size": 4096,
      "dynamic_entries": 1
    }
  ],
  "dynamic_table": [[":authority", "www.example.com"]],
  "dynamic_table_size": 57,
  "max_table_size": 4096
}
```

- 头部名与值按 UTF-8 解码；`never_indexed` 为本帧中采用 Never-Indexed 表示法的头部下标（0 起，升序）。
- `dynamic_table` 按最新条目在前（索引 62 在首位）列出最终动态表；`table_size` / `dynamic_table_size` 为按 RFC 7541 计算的当前表字节占用。
- 任意帧触发 RFC 7541 解码错误或协议违规时，该用例返回 `valid: false`、非空 `error`，`frames: []`、`dynamic_table: []`、`dynamic_table_size: 0`。
