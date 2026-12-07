# ctcbeam

`python3 -B ctcbeam_check.py <input.json> [...]`
按文件顺序输出 JSON 数组。
退出码 0 全有效，1 文件/JSON/结构错误，2 无参数。

## 输入
`{name:str,vocab:str[],blank_id?:int,operations:object[]}`
名称和操作非空，词表含至少两个互异的非空词元。
blank_id 为词表索引，默认 0。
操作含 op 与非空 T×V 有限数矩阵 logits，V 为词表大小。
op 为 greedy、ctc_loss、prefix_beam_search。
ctc_loss 需 `target:int[]`，元素为非空白词元索引。
prefix_beam_search 需正整数 beam_width。

## 输出
`{name:str,valid:bool,error:str|null,results:list}`
每项含 `op:str,ok:bool,error_code:str|null`。
greedy 返回 `ids:int[],tokens:str[],path_log_prob:num`（单条路径）。
ctc_loss 返回 `loss,log_prob:num|null`。
prefix_beam_search 返回 `beams:{ids:int[],tokens:str[],log_prob:num}[]`，概率降序。
同分按词元索引字典序，概率取自然对数，浮点保留六位。
错误码 `INVALID_TARGET`、`IMPOSSIBLE_ALIGNMENT`，成功为 null。

## 回归样本
`fixtures/regression_ctcbeam.json` 覆盖三种操作与两种错误码，
对应报告在 `fixtures/regression_ctcbeam.expected.json`。
日常回归对照：
`python3 -B ctcbeam_check.py fixtures/regression_ctcbeam.json | diff - fixtures/regression_ctcbeam.expected.json`
样本数值可由 `tests/test_ctcbeam.py` 中的全对齐暴力枚举独立核对。

参考 Graves 等（2006）及 Hannun（2017，[CTC](https://distill.pub/2017/ctc/)）。
