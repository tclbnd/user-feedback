# colscan

嵌入式二进制列式压缩存储（RLE / Delta 位打包 / 字典位打包 + CRC32 完整性校验 + RowGroup ZoneMap 谓词下推向量化过滤聚合）引擎（C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./colscan encode <rows.tsv> <out.colbin>
./colscan decode <in.colbin>
./colscan query <in.colbin> <query.txt>
./colscan bench
```

## 输入表格格式（`rows.tsv`）

制表符（`\t`）分隔文本：

- 第 1 行表头声明列名与类型：`<name>:<INT|STR>`（至少 1 列，列名仅含字母/数字/下划线）；
- 后续每行一条记录，字段数须与列数严格一致；`\N` 表示空值（NULL）；`INT` 列为合法 64 位带符号整数，`STR` 列为任意不含制表符/换行的 ASCII 字符串。

`./colscan encode <rows.tsv> <out.colbin>` 将表格按行组（每组至多 `8192` 行）编码为带魔数、每行组 ZoneMap（每列最小/最大值与空值标记）和 CRC32 校验和的二进制列存文件，并输出单行 JSON：
`{"op":"encode","rows":R,"cols":C,"row_groups":G,"raw_bytes":B0,"compressed_bytes":B1,"compression_ratio":ratio}`。

## 安全校验与解码（`decode`）

`./colscan decode <in.colbin>` 严格校验魔数、版本、文件边界、每行组 CRC32、位宽上限（`<= 64`）、字典索引边界与游程长度总和，逐行还原所有记录并计算 FNV-1a 64 位内容哈希，输出单行 JSON：
`{"op":"decode","valid":true,"rows":R,"cols":C,"row_groups":G,"null_cells":K,"row_hash":"<16位小写十六进制>"}`。

其中 `row_hash` 定义为初值 `14695981039346656037ULL`、乘数 `1099511628211ULL`：对每行每列依次混入（空值混入字符串 `"<NULL>"`，非空值混入其十进制或字符串文本，每字段后混入分隔字节 `0x1f`，每行后混入 `0x0a`）。

任意非法输入、文件截断、CRC32 损坏、畸形头、越界偏移/索引或非法位宽均须以退出码 `1` 安全退出并打印 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 谓词下推聚合查询（`query`）

`query.txt` 每行一条子句（忽略空行与 `#` 注释）：
- `WHERE <col> <EQ|NE|GE|LE|GT|LT> <val>`（可出现 0 或多条，逻辑与 `AND` 组合；空值单元格不满足任何比较谓词）；
- `GROUP_BY <col>`（可选，至多 1 条；空值归入键 `"<NULL>"`）；
- `AGG <COUNT|SUM|MIN|MAX> <col|*>`（必选且恰有 1 条；`COUNT *` 统计匹配行数，`SUM`/`MIN`/`MAX` 仅作用于 `INT` 列且跳过 NULL）。

输出单行 JSON：
`{"op":"query","groups_total":G,"groups_scanned":S,"groups_skipped":K,"matched_rows":M,"result":...}`
无 `GROUP_BY` 时 `result` 为标量整数（或 `MIN`/`MAX` 无非空匹配时为 `null`）；有 `GROUP_BY` 时 `result` 为按分组键字典序排列的 JSON 对象。必须利用行组 ZoneMap 剪枝跳过明显不可能命中的行组。

## 性能与质量要求

- `./colscan bench`：确定性生成 1,000,000 行 4 列数据编码落盘（压缩比 `>= 3.0`）并执行 20 次高选择性过滤聚合查询，要求 `ok == true`、全量结果精确、`skip_ratio >= 0.85`、`seconds <= 0.55`、峰值 RSS `<= 64 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
