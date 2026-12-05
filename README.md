# evmerge

WHATWG HTML Living Standard 的 Server-Sent Events。`data` 为 RFC 8259 JSON 对象。

```bash
python3 -B evmerge_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 参数序 `[{file:str,name:str,valid:bool,error:str|null,status,error_code,error_index,message}]`。退出2无参用法，1文件/JSON/Schema错（末四键null），其余0。

## 输入

- `name:str,events:[{type:str,…}]` 均非空，事件字段固定，计数和 index 为非负整数（不含布尔值）。
- `ping,message_stop` 无附加项。`message_start` 带 `message:{id:str,model:str,usage:{input_tokens,output_tokens}}`，ID/模型非空。
- `content_block_start` 带 `index,content_block`，块为 `{type:text,text:str}`、`{type:reasoning,reasoning:str}` 或 `{type:tool_use,id:str,name:str,input:{}}`（ID/名称非空）。
- `content_block_delta` 带 `index,delta`，后者为 `{type:text_delta,text:str}`、`{type:reasoning_delta,reasoning:str}` 或 `{type:input_json_delta,partial_json:str}`。`content_block_stop:{index}`。
- `message_delta` 带 `delta:{stop_reason,stop_sequence},usage:{output_tokens}`。stop_reason 取 end_turn/max_tokens/stop_sequence/tool_use/null，stop_sequence:str|null，均默认 null。

## 协议

- 忽略 ping。消息开始、零或多块、一或多消息增量、结束。块索引唯一且可交错。
- 工具参数按块拼接，关闭时解析对象，空串取 {}，禁重复键及 NaN/Infinity。非 null 停止字段覆盖旧值。
- 时序码 `MISSING_MESSAGE_START,DUPLICATE_MESSAGE_START,LATE_EVENT,OUT_OF_ORDER,TRUNCATED,MISSING_STOP_REASON`。
- 内容码 `DUPLICATE_BLOCK_INDEX,UNKNOWN_BLOCK,BLOCK_CLOSED,DELTA_TYPE_MISMATCH,INVALID_TOOL_INPUT,UNCLOSED_BLOCK,USAGE_REGRESSED,STOP_REASON_MISMATCH`。

## 输出

- status 为 complete/error。错误时 message=null，error_code 取首错，error_index 为零基下标（截断取事件数）。完成时错码与下标为 null。
- `message:{id,model,stop_reason,stop_sequence,content,usage:{input_tokens,output_tokens}}`。output_tokens 初值取开始事件，后取末个增量的累计值。
- content 按 index 升序，含 index,type 及 text、reasoning 或 id,name,input。文本为初值加顺序增量。
