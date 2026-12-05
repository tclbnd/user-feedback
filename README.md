# makefilex — GNU Make 规则解析、变量展开与增量构建规划引擎

纯 Python 3.9+ 标准库实现的 GNU Make 子集解析器、递归/立即变量求值器、模式规则匹配与基于 `mtime` 的增量构建规划工具。

## CLI 契约

```bash
python3 -B makefilex_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

- `name` 为非空字符串，`operations` 为非空列表，每项 `op` 为 `"plan"`。
- `makefile` 为字符串。`targets` 为可选非空字符串列表或 `null`；缺省或为 `null` 时取第一个非模式显式目标（跳过 `.PHONY` 声明）。
- `fs_mtimes` 为可选 `dict[str,int]`（非负严格整数，默认 `{}`）。
- `overrides` 为可选 `dict[str,str]`（默认 `{}`），优先于文件内变量赋值。

## GNU Make 语义

- 支持续行、注释、制表符命令行、赋值 `=`、`:=`、`?=`、`+=` 及 `$(VAR)`、`${VAR}`、`$$` 展开。
- 支持多目标、`.PHONY`、order-only 依赖与模式规则，选择声明顺序首个前提可满足的模式规则。
- 自动变量为 `$@`（目标）、`$<`（首常规依赖）、`$^`（常规依赖保序去重）、`$+`（常规依赖保留重复与顺序）、`$?`（新于目标、缺失或重建的常规依赖，保序去重）、`$*`（模式茎干）。

## 输出与错误码

- `plan` 返回 `{op:"plan", ok:bool, error_code:str|null, variables:dict[str,str], up_to_date:bool, steps:[Step]}`。
- `variables` 按名称升序排列，只含已定义变量的最终展开值。`Step` 为 `{target:str, reason:str, commands:list[str]}`。
- `steps` 按深度优先后序排列，依赖先于目标，同一目标仅构建一次。命令按 recipe 原顺序排列。
- `reason` 优先级依次为 `PHONY`、`MISSING`、`DEP_REBUILT`、`OUTDATED`。
- 操作错误码为 `SYNTAX_ERROR`、`ORPHAN_RECIPE`、`UNCLOSED_VAR_REF`、`RECURSIVE_VAR_LOOP`、`CYCLIC_DEPENDENCY`、`MISSING_DEPENDENCY`、`UNKNOWN_TARGET`。
- 操作出错时 `ok:false`、`up_to_date:false`、`variables:{}`、`steps:[]`。输入无效时，报告的 `results` 为 `[]`，`error` 提供错误消息。
