# satcdcl

工业级 CDCL 布尔可满足性求解器（双观察字面量、1-UIP 冲突学习、VSIDS 堆决策、Luby 重启、子句遗忘清理）与独立 RUP 不可满足证明生成及校验引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./satcdcl solve <in.cnf> [proof.rup]
./satcdcl verify <in.cnf> <proof.rup>
./satcdcl bench
```

## 输入与证明协议

- **DIMACS CNF 格式（`in.cnf`）**：
  - 忽略 `c ...` 注释行与空行；首条有效头行为 `p cnf <num_vars> <num_clauses>`（`num_vars >= 0`、`num_clauses >= 0`）；
  - 随后由 `0` 终止的整数文字序列构成子句（允许跨行或同行多子句，文字绝对值 `1..num_vars`，超界或格式非法判非法）；
  - 正确处理空子句（直接不可满足）、单文字子句、子句内重复文字去重与包含互补文字 `x, -x` 的重言子句。
- **求解命令（`solve`）**：
  - 可满足输出：`{"op":"solve","status":"SAT","vars":V,"clauses":C,"conflicts":CF,"decisions":DC,"model":[v1,v2,...]}`（`model` 长度为 `num_vars`，值为 `1..num_vars` 或 `-1..-num_vars`）；
  - 不可满足输出：`{"op":"solve","status":"UNSAT","vars":V,"clauses":C,"conflicts":CF,"decisions":DC,"proof_clauses":P}`；若提供了 `[proof.rup]` 路径，必须写出完整 RUP 证明文件（每行一个以 `0` 结尾的学习子句，末行为空子句 `0`）。
- **独立证明校验命令（`verify`）**：
  - 读入原始 CNF 与 `proof.rup`，按逆向单元传播（RUP：对每条待证子句 `L`，假设其所有文字取反后经已有子句集做单元传播必推导出冲突）逐条独立验证直至推导出空子句 `0`；
  - 合法输出 `{"op":"verify","valid":true,"checked_clauses":N}`，非法或未能推导冲突/空子句输出 `{"op":"verify","valid":false,"failed_step":K}`（退出码 `0`）。

输入文件缺失、CNF 语法非法、变量编号越界或子句数不匹配退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 性能与质量要求

- `./satcdcl bench`：求解 60 组混合难度 SAT/UNSAT 实例（含临界随机 3-SAT、图着色、拉丁方与鸽巢/Tseitin 异或环不可满足实例），对全部 SAT 结果做全量原始子句验证、对全部 UNSAT 结果由内置 RUP 校验器逐条验证证明至空子句，须满足 `ok == true`、`instances == 60`、`all_verified == true`、`seconds <= 0.50`、峰值 RSS `<= 48 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
