# regexnfa

抗灾难性回溯线性时间正则表达式编译（Thompson NFA + PikeVM 最左优先捕获组子匹配 + 无捕获懒惰 DFA 加速）引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./regexnfa run <case.txt>
./regexnfa bench
```

## 支持语法与匹配语义

- **语法子集**：
  - 字面字符、任意非换行点号 `.`、行首 `^` 与行尾 `$` 锚点；
  - 字符类 `[abc]`、范围 `[a-z0-9]`、取反 `[^0-9]`、转义 `\d` `\w` `\s` `\D` `\W` `\S` `\n` `\t` `\\` 及元字符转义 `\.` `\+` `\*` `\?` `\(` `\)` `\[` `\]` `\|` `\^` `\$` `\{` `\}`；
  - 分支 `A|B`、捕获组 `(...)`、非捕获组 `(?:...)`；
  - 贪婪量词 `*` `+` `?` `{m}` `{m,}` `{m,n}` 及非贪婪量词 `*?` `+?` `??` `{m,n}?` `{m,}?`。
- **匹配语义（Perl / RE2 最左优先）**：
  - 优先返回起始下标最小的匹配；同一起始位置按分支从左到右、贪婪量词优先延伸、非贪婪量词优先结束的优先级决定；
  - 捕获组数组 `groups` 索引 `0` 为完整匹配 `[start, end]`，`1..K` 为各捕获组（未参与匹配则为 `[-1, -1]`）；
  - `FINDALL` 返回所有非重叠最左匹配；遇零宽匹配（`start == end`）记录该匹配后前进 1 字节继续搜索，严禁陷入死循环。
- **线性时间保障**：
  - 无论面对 `(a+)+b`、`a?^30 a^30`、`((a|aa)+)+c` 或嵌套可空量词 `((a*)*)+` 等高危对抗表达式，匹配时间均严格受限于 $O(|P| \cdot |S|)$，绝不发生指数回溯或栈溢出。

## 脚本协议（`case.txt`）

每行以制表符 `\t` 分隔指令与参数（忽略空行与 `#` 注释；支持转义序列 `\n` `\t` `\\` 于文本参数中还原）：

- `FULLMATCH\t<pattern>\t<text>`：全串匹配，输出 `{"op":"fullmatch","matched":true|false,"groups":[[s0,e0],...]}`；
- `SEARCH\t<pattern>\t<text>`：首个最左子串匹配，输出 `{"op":"search","matched":true|false,"groups":[[s0,e0],...]}`；
- `FINDALL\t<pattern>\t<text>`：全部非重叠子串匹配，输出 `{"op":"findall","count":C,"matches":[[s,e],...]}`；
- `COMPILE_BAD\t<pattern>`：校验非法正则是否被拒绝，合法拒绝输出 `{"op":"compile_bad","rejected":true}`。

遇到非法正则（非 `COMPILE_BAD` 指令）、缺失文件、空脚本或非法指令时退出码 `1` 并输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./regexnfa bench`：运行 40 组 ReDoS 高危对抗正则（含嵌套量词与 `a?^35 a^35` 等）与 1,000,000 字节多规则日志扫描加捕获提取，要求 `ok == true`、`redos_cases == 40`、`log_bytes == 1000000`、`exact_verified == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
