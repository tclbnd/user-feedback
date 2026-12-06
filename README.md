# secretleak · 工具输出与日志凭证泄露审计

依据 RFC 4648 §3.2、§4、§5、§8（填充、Base64、URL 安全 Base64、Base16），RFC 3986 §2.1（百分号编码），RFC 8259（JSON）与 RFC 6901（JSON Pointer）。

## 命令行

```bash
python3 -B secretleak_check.py <input.json> [...]
python3 -B -m unittest discover -s tests
```

stdout 为与参数同序的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空 `name`、非空 `secrets`、`placeholders`（非空字符串列表，默认 `[]`）与非空 `chunks`。
- `secrets` 每项 `{id, value, public_prefix: null}`：`id` 唯一且只含 `[A-Za-z0-9_.-]`；`value` 为至少 8 个可打印 ASCII 字符（不含空白）且互不相同；`public_prefix` 是 `value` 的可公开前缀，其后至少还有 6 个字符。
- `chunks` 每项 `{index, kind: "text", content}`，`index` 为唯一非负整数，`kind` 取 `text`/`json`；`json` 分片内容须是 RFC 8259 合法 JSON 文本。

## 口径

- 检测 `value` 及其私有部分的明文与编码形式，`encoding` 取 `plain`、`url`、`base64`、`hex`：Base64 含标准与 URL 安全字母表、带或不带 `=` 填充；Hex 为全小写或全大写；`url` 指命中区间内含 `%HH` 三元组。
- 公开前缀单独出现不算泄露；与某个占位符相同的 `value` 视为未注入，完全落在占位符出现区间内的命中不计；同一 secret 被另一命中包含的区间不重复报告。
- `index` 连续的 `text` 分片按序拼成一条流检测，跨片命中在涉及的每个分片各记一条，`split: true`。
- `json` 分片只检测和改写字符串值，键名与其他类型不动。
- 命中区间替换为 `[REDACTED:<id>]`，重叠区间合并为一个标记，`id` 取起点最早（同起点取更长）的命中。

## 输出

- 报告 `{file, name, valid: bool, error: str|null, leaked, findings, chunks}`，无效时后三项为 `null`；`leaked` 为升序 secret id。
- `findings` 每项 `{chunk_index, path, start, end, secret_id, encoding, split: bool}`；`text` 分片 `path` 为 `null`，偏移相对分片 `content`；`json` 分片 `path` 为 JSON Pointer，偏移相对解码后的字符串值；按 `(chunk_index, start, end, secret_id, path)` 升序。
- `chunks` 按 `index` 升序，每项 `{index, kind, content}`；`json` 分片紧凑序列化（分隔符无空格，非 ASCII 原样输出）。
