# chunkdiff

规范：RFC 6962 §2.1 Merkle Tree Hash，FIPS 180-4 SHA-256。

## CLI

```bash
python3 -B chunkdiff_check.py <input.json> [input.json ...]
python3 -B -m unittest discover -s tests
```

无参数退出 `2`，文件、JSON 或 Schema 有错退出 `1`，其余退出 `0`。

## 输入

- `{name:str,snapshot:Snapshot,batches:[Batch],queries:[str]=[]}`。名称和查询词非空。
- `Snapshot={version:int,documents:[{doc_id:str,chunks:[Chunk]}],vector_store:[str]}`。版本非负，向量库缺省为存活向量集合，给定时取并集。
- `Chunk={chunk_id:str,parent:str|null=null,text:str}`。分块 ID 在文档内唯一，父引用同文档且无环。
- `Batch={batch_id:str,version:int,ops:[Op]}`。批次 ID 唯一，版本严格递增，操作数组非空。
- `Op={op:str,doc_id:str}`。`upsert` 用 `chunks:[Chunk]` 替换文档，带 `expected_root:str|null=null`。`delete_chunk` 带 `chunk_id:str`，`delete` 无附加字段。

## 输出

- 参数序 `[{file:str,name:str,valid:bool,error:str|null,batches,final}]`，非法输入的 `batches,final` 为 `null`。
- `batches:[{batch_id,status:"committed"|"rolled_back",error_code:str|null,failed_op:int|null,version:int,ops,reembed:int,reclaimed_vectors:[str]}]`。
- 批次原子提交。`failed_op` 为失败操作的零基下标或 `null`，回滚时变更和回收列表为空，重嵌入数为零。
- `ops:[{op,doc_id,root:str|null,added:[str],changed:[str],removed:[str],unchanged:[str]}]`。重嵌入数统计新增及文本变更的分块。
- 文档根为输入顺序的 UTF-8 文本的 MTH，用 64 位小写十六进制表示。向量 ID 为 `vec-` 加文本哈希前 16 位。
- `reclaimed_vectors` 列出提交后回收的无引用向量。
- `final:{version:int,documents:[{doc_id,root,chunks:int}],vectors:int,terms:int,postings:int,query_hits:{str:[str]}}`。
- 词项为小写 `[0-9a-z]+`，引用键为 `doc_id#chunk_id`。文档、分块 ID、回收向量与命中引用升序。
- 错误码 `VERSION_NOT_MONOTONIC,DOC_NOT_FOUND,CHUNK_NOT_FOUND,DUPLICATE_CHUNK,PARENT_MISSING,PARENT_CYCLE,ROOT_MISMATCH`。
