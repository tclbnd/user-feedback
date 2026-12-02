# fixrouter

`fixrouter` 是基于 Python 3.9 标准库的交易接入网关协议校验与会话序号引擎，遵循 **FIX 4.4（Financial Information eXchange 4.4）** TagValue 编码与会话层规范。

## 目录结构

`fix_inspect.py`（CLI 入口）、`fixrouter/__init__.py`、`fixrouter/engine.py`（导出 `inspect_session`、`parse_message`、`FixError`）、`fixtures/`、`tests/test_fixrouter.py`。

## 输入 JSON 格式

CLI 接受一个或多个会话 JSON 文件，每个文件为一个对象：

```json
{
  "name": "basic_order_flow",
  "initial_expected_seq": 1,
  "messages": [
    { "id": "m1", "raw_b64": "OD1GSVguNC40..." }
  ]
}
```

- `name`（可选）：用例名，缺省取文件名（不含扩展名）。
- `initial_expected_seq`（可选）：初始期望入站序号，默认 `1`。
- `messages`：按到达顺序排列的原始报文数组；每项含 `id` 与原始字节负载 `raw_b64`（Base64）或 `raw_hex`（十六进制）。

## CLI 与输出契约

```bash
python3 -B fix_inspect.py fixtures/basic_order_flow.json [more.json ...]
```

向标准输出打印 JSON 数组（缺参数退出码 `2`，正常处理退出码 `0`），每个输入文件对应一项：

```json
[{
  "name": "basic_order_flow",
  "valid": true,
  "final_expected_seq": 3,
  "disconnected": false,
  "results": [
    {
      "id": "m1", "valid": true, "action": "accept", "msg_type": "A", "seq_num": 1,
      "resend_range": null, "fields": { "8": "FIX.4.4", "35": "A", "34": "1" },
      "groups": {}, "error": null
    }
  ]
}]
```

- `action` 取值：正常接收推进序号 `"accept"`、序号缺口触发补发 `"resend_request"`（`resend_range` 为 `[expected, seq - 1]`）、迟到可能重复忽略 `"ignore_dup"`、报文非法拒收 `"reject"`、序号过低断连 `"disconnect"`、断连后丢弃 `"disconnected"`。
- `fields` 存放顶层标量标签键值（二进制数据载荷以小写十六进制字符串表示）；`groups` 以重复组计数标签为键存放拆包后的条目数组，嵌套子组以子组计数标签直接存放在对应条目内。
- 顶层 `valid` 当且仅当存在至少一条结果且所有 `results[*].valid` 为 `true` 时为 `true`。
