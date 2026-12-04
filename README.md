# ddlaudit — PostgreSQL 在线 DDL 锁冲突与零停机变更审计引擎

## 运行入口

```bash
python3 -B ddlaudit_check.py fixtures/basic_ddl.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`ddlaudit` 包需导出：
- `DdlAuditError(ValueError)`：SQL 词法错误（未闭合引号/注释）、不支持语句、非法事务嵌套/未闭合事务或 Schema 违规时抛出。
- `split_statements(sql)`：按标准 SQL 词法剥离注释并切分语句列表。
- `audit_migration(sql, existing_schema=None)`：审计整段迁移脚本的锁矩阵、表重写、风险码与事务持锁摘要。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 规范契约

审计逻辑遵循 **PostgreSQL 14+ DDL 锁级别与表重写规则**。锁强度严格递增顺序为：
`SHARE UPDATE EXCLUSIVE < SHARE < SHARE ROW EXCLUSIVE < ACCESS EXCLUSIVE`。

### 1. 输入格式（词法/语法/Schema 违规抛 `DdlAuditError`）
- `existing_schema`（可选字典，默认 `{}`）：映射 `table_name -> {"columns": {col: {"type": str, "nullable": bool}}, "validated_not_null_checks": [col, ...] (可选), "indexes": [idx, ...] (可选)}`（表名、列名、索引名按小写规范化；`DROP INDEX` 若匹配到某表已声明或本批新建的索引则记锁到该表，否则以索引名小写作为锁键；若被引用对象为已存在存量表，则按存量表风险审计；若由本迁移中的 `CREATE TABLE` 新建，则在同迁移后续语句中视为新建空表，不触发存量阻塞/重写/扫描风险）。
- `sql`：字符串，支持 `--` 单行注释、`/* ... */` 块注释、单引号字面量 `'...'`（支持 `''`）与双引号标识符 `"..."`（支持 `""`），语句以 `;` 分隔（末尾 `;` 可选，忽略空语句）。
- 事务控制：`BEGIN [TRANSACTION]` 开启显式事务，`COMMIT [TRANSACTION]` 提交；禁止嵌套 `BEGIN`、禁止事务外 `COMMIT`、禁止文件结束时存在未提交的 `BEGIN`。

### 2. 支持语句与风险码约定
支持语句：`BEGIN`, `COMMIT`, `CREATE TABLE [IF NOT EXISTS]`, `DROP TABLE [IF EXISTS]`, `CREATE [UNIQUE] INDEX [CONCURRENTLY] [IF NOT EXISTS]`, `DROP INDEX [CONCURRENTLY] [IF EXISTS]`, `ALTER TABLE <table> <action> [, <action> ...]`（动作含 `ADD COLUMN`, `DROP COLUMN [IF EXISTS]`, `ALTER COLUMN <col> TYPE <type>`, `ALTER COLUMN <col> SET NOT NULL`, `ADD CONSTRAINT <name> FOREIGN KEY (...) REFERENCES <parent>(...) [NOT VALID]`, `ADD CONSTRAINT <name> CHECK (...) [NOT VALID]`, `VALIDATE CONSTRAINT <name>`, `RENAME TO <new>`, `RENAME COLUMN <old> TO <new>`）。

风险码集合（每条语句 `risks` 按字母序去重）：
- `CONCURRENT_IN_TX`：在显式事务块内执行 `CREATE/DROP INDEX CONCURRENTLY`。
- `TABLE_REWRITE`：对存量表触发整表重写（如易变函数默认值 `NOW()`/`CURRENT_TIMESTAMP`/`CLOCK_TIMESTAMP()`/`RANDOM()`/`GEN_RANDOM_UUID()`/`UUID_GENERATE_V4()`，或非二进制兼容的列类型变更）。
- `NOT_NULL_WITHOUT_DEFAULT`：对存量表 `ADD COLUMN ... NOT NULL` 未提供 `DEFAULT`。
- `BLOCKS_WRITES`：对存量表执行非并发 `CREATE INDEX`（持有 `SHARE` 锁）。
- `BLOCKS_READS_AND_WRITES`：对存量表执行非并发 `DROP INDEX` 或 `DROP TABLE`（持有 `ACCESS EXCLUSIVE` 破坏性操作）。
- `FULL_TABLE_SCAN_LOCK`：对存量表在 `ACCESS EXCLUSIVE` 下触发全表扫描（如无对应已校验 `CHECK (col IS NOT NULL)` 时的 `SET NOT NULL`，或不带 `NOT VALID` 的 `ADD CONSTRAINT ... CHECK`）。
- `UNVALIDATED_FK_SCAN`：对存量表添加 `FOREIGN KEY` 未带 `NOT VALID`。
- `BREAKING_RENAME`：对存量表执行 `RENAME TO` 或 `RENAME COLUMN`。

### 3. 输出结构
`audit_migration` 返回：
```json
{
  "op": "audit",
  "statements": [
    {
      "index": 1,
      "kind": "ALTER_TABLE",
      "in_transaction": false,
      "locks": {"orders": "ACCESS EXCLUSIVE"},
      "table_rewrite": false,
      "risks": []
    }
  ],
  "transactions": [
    {"tx_index": 1, "held_locks": {"orders": "ACCESS EXCLUSIVE"}, "risks": []}
  ],
  "all_risks": [],
  "safe_for_zero_downtime": true
}
```
- `locks` / `held_locks` 按表名字母序排列，同一表取最高锁级别；`BEGIN`/`COMMIT` 本身 `locks` 为 `{}`、`risks` 为 `[]`。
- `all_risks` 为所有语句 `risks` 的去重字母序合集；`safe_for_zero_downtime` 当且仅当 `len(all_risks) == 0`。

### 4. 用例格式
顶层含非空字符串 `name` 与非空列表 `operations`，支持 `{"op": "audit", "sql": str, "existing_schema": {...} (可选)}`。
