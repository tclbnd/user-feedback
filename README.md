# awkmini 值班报表

Python 3.9+。在工程目录运行 `python3 -B awkmini_check.py fixtures/shift.json`。请求为 UTF-8 JSON。对象的 `program` 是报表脚本文本，`inputs` 是按接收次序传入的文件内容字符串列表。每个字符串代表一份独立的来件，空列表可用于预览报表。调用方可以直接使用 `render(program, inputs)`，返回完整报表文本。

脚本采用 AWK 的模式与动作写法。支持 `BEGIN`、`END`、无条件块、`/表达式/` 和两个正则组成的范围。可以省略正则模式的动作。每个花括号里的语句用分号或换行隔开。动作支持赋值和 `print`，参数用逗号隔开。值可用 JSON 写法的双引号字符串、非负整数、字段及 `NR`、`FNR`、`NF`。用 `$0`、`$1` 这类写法访问字段，也接受 `$NF`。分隔变量有 `FS`、`RS`、`OFS`、`ORS`，其中输入记录格式在 `BEGIN` 设置。输入按 LF 处理，字段分隔符可取空格、其它单字符或常用 POSIX 扩展正则。

## Output

标准输出是一行 JSON，`output` 放原样报表文本，包括空格和换行。正常报告退出 0，请求结构或脚本文本无法读取时输出 `{"error":"request"}` 并退出 1。样例文件可直接用于本地回放。执行 `python3 -B -m unittest discover -s tests` 检查基本用法。
