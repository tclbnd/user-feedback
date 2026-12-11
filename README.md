# cdclsat

零外部依赖布尔可满足性（SAT）约束求解引擎（C++17，标准库实现），支持标准 DIMACS CNF 求解与工业级公式性能基准。

## 构建与运行

```bash
make all
make test
make asan
./cdclsat solve <formula.cnf>
./cdclsat bench
```

## 输入协议（DIMACS CNF）

- 忽略空行及以 `c` 开头的注释行；
- 必须包含且仅包含一条声明行 `p cnf <nvars> <nclauses>`（`nvars >= 0`、`nclauses >= 0`）；
- 随后包含 `nclauses` 条以 `0` 终止的子句（允许跨多行或单行多子句），非零整数文字须满足 `1 <= abs(lit) <= nvars`；
- 允许空子句（单个 `0`，直接判定 `UNSAT`）、子句内重复文字及重言子句（同时含 `x` 与 `-x`）；
- 缺失文件、缺失或重复 `p cnf` 头、子句数不匹配、未以 `0` 结尾、文字越界、非法词元或非法参数均须返回退出码 `1` 并输出 `{"ok":false,"error":"INVALID"}`。

## 输出协议

- `./cdclsat solve <formula.cnf>`（退出码 `0`）：
  - 可满足时：`{"op":"solve","ok":true,"status":"SAT","vars":V,"clauses":C,"verified":true,"model":[1,-2,...]}`（`model` 长度为 `V`，第 `i` 项为 `+(i+1)` 或 `-(i+1)`，使全部 `C` 条子句为真）；
  - 不可满足时：`{"op":"solve","ok":true,"status":"UNSAT","vars":V,"clauses":C,"verified":true,"model":[]}`。
- `./cdclsat bench`：
  - 依次求解 16 组内置确定性中大规模约束公式（含组合逻辑电路等价性检查、图 3/4-着色、N-Queens 与高冲突 UNSAT 鸽巢/奇偶公式），独立校验所有 `SAT` 赋值与预期判定状态，输出单行 JSON：
    `{"op":"bench","ok":true,"instances":16,"sat_count":9,"unsat_count":7,"verified_all":true,"conflicts":...,"checksum":"<16hex>","seconds":0.05,"peak_rss_bytes":12000000}`
  - 性能要求：`ok == true`、`instances == 16`、`sat_count == 9`、`unsat_count == 7`、`verified_all == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`，`make test` 与 `make asan` 零告警。
