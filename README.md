# ndjsonrpc

混合消息帧（LSP `Content-Length` 帧 + 裸 NDJSON 行）与多通道代码补丁块（`<<<<<<< SEARCH` / `=======` / `>>>>>>> REPLACE`）任意切分流式解析状态机（C11）。

## 命令入口

```bash
make all
make test
make asan
./ndjsonrpc parse <file.rpc> [chunk_size]
./ndjsonrpc bench
```

## 协议与状态机规范

### 1. 混合消息帧层

流中可自由混排以下两种消息帧（空行直接忽略，支持 `\r\n` 与 `\n` 行尾，跨分片断开的 `\r\n` 须合并为单个行尾）：
1. **裸 NDJSON 帧**：以 `{` 开头的单行 JSON 对象；
2. **`Content-Length` 帧**：由若干 `Header: Value` 头行后接一个空行构成头段，头名大小写不敏感：
   - 必须提供恰好一个合法的 `Content-Length`（非负十进制整数 `1..65536`，若同一帧段出现重复且值不同的 `Content-Length`、或非数字/超限/缺少该头，则计入 `errors += 1` 并跳过至下一有效帧恢复）；
   - 空行后紧跟精确 `N` 字节 JSON 载荷（若流提前截断不足 `N` 字节，计入 `errors += 1`）。

### 2. 多通道补丁块状态机

每条有效载荷为 JSON 对象：`{"ch": <0..15>, "chunk": "<json-escaped-text>"}`（非法 JSON、缺字段或 `ch` 越界计入 `errors += 1` 并继续后续帧）。

为每个通道 `ch`（0..15）独立维护行感知补丁状态机（支持 `\r\n` 统一规范为 `\n` 判行）：
- **行首严格定界规则**：仅当去除行尾 `\n`/`\r\n` 后的整行文本**精确等于**以下定界串时才触发迁移（行前含空格或行中夹带该符号均视为普通内容）：
  - 在 `PLAIN` 态遇到整行 `<<<<<<< SEARCH` → 进入 `IN_SEARCH` 态；
  - 在 `IN_SEARCH` 态遇到整行 `=======` → 进入 `IN_REPLACE` 态；
  - 在 `IN_REPLACE` 态遇到整行 `>>>>>>> REPLACE` → 完成一条补丁块：`patches += 1`、更新 `patch_digest`，返回 `PLAIN` 态；
  - 在 `IN_SEARCH` 态直接遇到 `>>>>>>> REPLACE` 或嵌套 `<<<<<<< SEARCH`，计入 `errors += 1` 并按对应状态安全恢复；
- `PLAIN` 态的每一行（含行尾 `\n` 或流尾无换行残行）计入 `plain_bytes` 并更新 `plain_digest`；
- `IN_SEARCH` / `IN_REPLACE` 态内部各内容行（含行尾 `\n`）分别计入 `search_bytes` / `replace_bytes` 并同步更新 `patch_digest`；
- 流结束时若通道停留在 `IN_SEARCH` 或 `IN_REPLACE`，计入 `errors += 1`。

### 3. 输出格式与性能目标

- `./ndjsonrpc parse <file.rpc> [chunk_size]` 输出 JSON：
  ```json
  {"ok":true,"frames":F,"patches":P,"plain_bytes":A,"search_bytes":S,"replace_bytes":R,"errors":E,"plain_digest":"<16hex>","patch_digest":"<16hex>"}
  ```
- `./ndjsonrpc bench`：流式处理 `>= 32 MiB` 多通道混合补丁流，解码吞吐 `>= 110 MiB/s`、峰值驻留内存 `<= 12 MiB`。
