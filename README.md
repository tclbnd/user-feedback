# mt940 流水核对

在工程目录运行 `python3 -B mt940_check.py fixtures/daily.mt940`。Python 3.9+，读取 UTF-8 的 MT940 文本正文。一份文件是一张账单，可有多页，按接收顺序提供。支持 LF 与 CRLF，可在页后放一行 `-`。本接口的短年份按 2000 年起算，只有月日的入账日就近配年。也可直接调用 `audit(text)`。

## Output

响应为 JSON 对象。`pages` 每页有 `reference`、`account`、整数 `statement` 和 `sequence`，另有 `opening`、`closing` 与计算期末 `computed`。余额对象有 `tag`、`mark`、`date`、`currency`、`amount`。按顺序列出的 `transactions` 含 `value_date`、`entry_date`、`mark`、`funds_code`、`amount`、`type`、`reference`、`bank_reference`、`details`、`memo`、`running`。日期用 ISO 格式，可选标识或日期缺省时为 null，附文缺省为空串。金额是带符号的普通十进制字符串，去掉冗余小数零。

审计问题列在 `issues`，含实际页次 `page`、源文件 `line` 和 `code`。代号为 duplicate_reference、account、statement、sequence、opening_tag、closing_tag、currency、carry、balance。可读报文退出 0。文件打不开时为 `{"error":"input"}`，结构损坏时为 `{"error":"format","line":行号}`，均退出 1。
