# piecetable — 持久化平衡片段表多视图文本引擎

面向大体积多语言文档的零外库 C++17 文本编辑核心，提供字节偏移、UTF-8 码点偏移与 `(line, col)` 三视图互转、跨片段混合行尾处理、多光标重叠选区合并以及持久化结构共享快照与撤销重做历史。

## 构建与测试

```bash
make all        # 编译发布版 ./piecetable
make test       # 运行基础单元测试
make asan       # 使用 ASan/UBSan 编译并运行内存诊断测试
make bench      # 运行 2 MiB 多语言文档 60,000 次编辑基准压测
```

## CLI 协议

- `./piecetable run <script.txt>`：按行读取并执行文本编辑脚本，每条产生输出的命令打印一行 JSON；若遇到非法 UTF-8、越界偏移、在多字节字符内部劈裂、在 `\r\n` 夹缝处查询坐标或引用不存在快照，输出 `{"error":"INVALID"}` 并以退出码 `1` 退出。
- `./piecetable bench`：运行内置确定性大规模压测并输出单行 JSON 指标。

## 支持命令与语义

文本参数位于行尾，支持转义 `\n`、`\r`、`\t`、`\\`、`\xHH` 以及原生 UTF-8 字节，且必须构成合法 UTF-8。逻辑换行将 `\r\n` 视为单个换行，孤立 `\r` 与孤立 `\n` 各视为单个换行；行号与列号均为 0-based，列号按该行不含末尾换行符的 UTF-8 码点计数。

- `INIT [text]`：以 `text` 初始化文档并重置撤销/重做栈与快照表，输出 `{"bytes","chars","lines"}`。
- `INS <byte_off> [text]`：在合法 UTF-8 字节边界插入文本，压入撤销历史并清空重做栈。
- `DEL <byte_off> <byte_len>`：删除合法 UTF-8 字节边界区间 `[byte_off, byte_off+byte_len)`，压入撤销历史并清空重做栈。
- `MULTI_EDIT <K>` 后紧跟 `K` 行 `<start_byte> <end_byte> [text]`：按原文档字节坐标对多选区执行原子批改；自动合并重叠选区（同起止纯插入按顺序拼接），按单步写入撤销历史，输出 `{"bytes","chars","lines","merged_ops"}`。
- `SNAP <name>`：保存当前只读持久化快照，输出 `{"snap","bytes","chars","lines"}`。
- `UNDO` / `REDO`：撤销或重做一步，输出 `{"applied","bytes","chars","lines"}`。
- `RESTORE <name>`：恢复至指定快照并记入撤销历史，输出 `{"snap","bytes","chars","lines"}`。
- `SLICE <byte_off> <byte_len>` / `SNAP_SLICE <name> <byte_off> <byte_len>`：读取合法 UTF-8 字节边界切片，输出 `{"hex","bytes","chars"}`。
- `BYTE_TO_POS <byte_off>` / `CHAR_TO_POS <char_off>`：定位合法光标位置（拒绝多字节内部与 `\r\n` 夹缝），输出 `{"byte","char","line","col"}`。
- `POS_TO_OFFSET <line> <col>`：将合法 `(line, col)` 转为 `{"line","col","byte","char"}`。
- `STATS` / `SNAP_STATS <name>`：输出字节数、码点数、行数、历史深度、快照数及全文 FNV-1a 64 位摘要 `hash`。

## 性能与内存门槛

`./piecetable bench` 需满足 `ok == true`、`edits >= 60000`、`snapshots >= 500`、`seconds <= 0.65` 且峰值 RSS `<= 64 MiB`，并在 `make asan` 下零告警。
