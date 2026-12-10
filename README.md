# diffpatch

大规模文本线性空间精确最短差异比对（Myers Divide-and-Conquer SES）、三方合并冲突检测（diff3）与原子补丁应用引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./diffpatch diff <a.txt> <b.txt> <patch.diff>
./diffpatch apply <a.txt> <patch.diff> <out.txt>
./diffpatch merge3 <base.txt> <ours.txt> <theirs.txt> <out.txt>
./diffpatch bench
```

## 行模型与命令契约

所有文本文件按 `\n` 拆分为行序列（若文件非空且以 `\n` 结尾，结尾换行不额外产生空行；完全空文件为 `0` 行；去除行尾 `\r` 仅不作隐式篡改，保留原始内容）。

1. **`./diffpatch diff <a.txt> <b.txt> <patch.diff>`**
   - 使用线性空间精确最短编辑脚本算法计算 `a.txt` 到 `b.txt` 的最小编辑距离（只允许按行删除与插入，最小化 `insertions + deletions`）。
   - 将标准 Unified Diff（每块 3 行上下文，含 `--- a`、`+++ b` 及 `@@ -s1,c1 +s2,c2 @@` 块头；两文件完全相同时写出空补丁）写入 `<patch.diff>`。
   - 标准输出单行 JSON：`{"op":"diff","lines_a":N,"lines_b":M,"edit_distance":D,"insertions":I,"deletions":R,"hunks":H}`。

2. **`./diffpatch apply <a.txt> <patch.diff> <out.txt>`**
   - 严格校验补丁头与每个 hunk 的上下文行及删除行。当行号存在漂移时，在原声明位置前后 `±64` 行范围内搜索最接近且唯一无歧义匹配的上下文位置并应用。
   - 若补丁格式损坏，退出码 `1` 输出 `{"error":"INVALID"}` 且不写出 `<out.txt>`；若任意 hunk 上下文无法匹配或产生歧义，原子拒绝，退出码 `1` 输出 `{"error":"PATCH_REJECTED"}` 且不写出 `<out.txt>`。
   - 成功时写出 `<out.txt>` 并输出：`{"op":"apply","ok":true,"hunks_applied":H,"max_offset":O,"out_lines":L}`。

3. **`./diffpatch merge3 <base.txt> <ours.txt> <theirs.txt> <out.txt>`**
   - 基于 `diff(base, ours)` 与 `diff(base, theirs)` 执行三方区间对齐合并：
     - 仅一方改动直接采纳；
     - 双方在同一区段做出**逐行完全相同**的改动（假冲突）必须自动静默合并不计冲突；
     - 双方在同一或重叠区段做出不同改动（含一方删除另一方修改）计为真冲突，并在 `<out.txt>` 中输出标准冲突块：
       ```text
       <<<<<<< OURS
       ...
       =======
       ...
       >>>>>>> THEIRS
       ```
   - 标准输出单行 JSON：`{"op":"merge3","clean":true|false,"conflicts":C,"convergent_merges":K,"out_lines":L}`。

任意缺失文件或非法参数退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数个数错误退出码 `2`。

## 性能与质量要求

- `./diffpatch bench`：在 80,000 行大文件上执行局部 1,000 处修改的最短差异比对、补丁往返无损还原以及三方大文件并发合并压测，要求 `ok == true`、精确最小编辑距离、逐行哈希 100% 还原、`seconds <= 0.50`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
