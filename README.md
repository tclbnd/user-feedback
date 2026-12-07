# mt940 流水核对

在工程目录运行 `python3 -B mt940_check.py fixtures/daily.mt940`。样例：`daily.mt940` 是冲正标志与多行附言的周五差额场景，`pages.mt940` 是两页续页、借方期初与 RC/RD 冲正，`gap.mt940` 是丢页、混入别的账户、换页接不上与本页余额差，`mixed.mt940` 是同一文件内 LF/CRLF/CR 三种换行混排的回放样例。Python 3.9+，读取 UTF-8 的 MT940 文本正文（容忍开头 BOM）。一份文件是一张账单，可有多页，按接收顺序提供；不同页面可以混用 LF、CRLF、CR 换行，`line` 按物理行计数。可在页后放一行 `-` 结束报文。本接口的短年份按 2000 年起算，只有月日的入账日按距值日最近的年份配年。也可直接调用 `audit(text)`。

## Output

响应为 JSON 对象。`pages` 每页有 `reference`、`account`、整数 `statement` 和 `sequence`，另有 `opening`、`closing` 与计算期末 `computed`。余额对象有 `tag`、`mark`、`date`、`currency`、`amount`。按来件顺序列出的 `transactions` 含 `value_date`、`entry_date`、`mark`、`funds_code`、`amount`、`type`、`reference`、`bank_reference`、`details`、`memo`、`running`。日期用 ISO 格式，可选标识或日期缺省时为 null，附文缺省为空串。金额是带符号的普通十进制字符串，去掉冗余小数零；内部按逗号小数解析为最小记账单位（分）精确运算，浮点不参与对账，差到 1 分也能在 `computed` 与 `closing.amount` 的比较中定位。`mark` 保留银行原文标志（`D`/`C` 以及冲正标志 `RC`/`RD`，并兼容标准后缀 `CR`/`DR`），而 `amount`、`running` 按实际资金方向带符号：`D`、`RC` 记借方（负），`C`、`RD` 记贷方（正）——R 前缀冲正按所冲原方向反向入账（如 `RC` 是冲回一笔贷方，本笔为借）。多行 `:86` 附言的后续行按原顺序以换行符拼在对应交易的 `memo` 下，与原件逐行可对照。

审计问题列在 `issues`，每项含实际页次 `page`（文件内页序，从 1 开始，即 `pages` 下标加一）、源文件物理行号 `line` 和 `code`，并按 `page`、`line` 排序，便于直接拿输出与原件对照。代号含义：`duplicate_reference` 两页 `:20` 引用相同（同一报文重复导入/重页，记在后一页的 `:20` 行）；`account` 同一账单的 `:25` 账号不一致（混入别的账户，记在后一页 `:25` 行）；`statement` 文件内 `:28C` 账单号不一致；`sequence` `:28C` 页次跳号（丢页）、重号（重页）、乱序或首页页次不为 1（记在对应 `:28C` 行）；`opening_tag` 首页/续页期初标签应为 `60F`/`60M`；`closing_tag` 末页/中间页期末标签应为 `62F`/`62M`；`currency` 余额或交易 `funds_code` 币种不一致；`carry` 换页时上一页报文期末与下一页报文期初不等（精确到分，记在下一页期初行）；`balance` 本页期初加逐笔结余后与报文期末不符（记在 `:62` 行）。能读出但对不上账只产生 `issues`，报文仍正常输出且退出 0。文件打不开时为 `{"error":"input"}`，结构损坏（字段无法解析）时为 `{"error":"format","line":行号}`，均退出 1。
