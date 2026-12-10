# compactgc

三色增量标记、写屏障与绕行钉住对象的滑动压缩堆内存回收器（C++17）。

## 托管堆语义与核心契约

引擎管理一块连续线性字节堆 `[0, heap_bytes)`（对象按 8 字节对齐），对外通过对象句柄 `oid` 访问，内部维护每个存活对象的真实堆字节偏移 `addr`、`size`（8 字节对齐）、`tag`（载荷特征值）、`num_fields` 个引用槽位以及 `pinned` 标志：
- **三色增量标记与写屏障**：`GC_START` 开启增量回收周期，`GC_STEP <budget>` 每次最多扫描 `budget` 个灰对象。增量周期进行期间，变异器执行 `SET_FIELD` 或 `ALLOC` 必须由写屏障维护三色不变式（确保「黑指白 + 灰断白」及期间新分配对象绝不丢失）。
- **绕行钉住对象的滑动压缩**：所有标记阶段存活对象进入压缩阶段；`pinned == true` 的对象堆地址 `addr` 必须保持绝对不变（`pinned_moves == 0`）；所有非钉住存活对象紧凑滑入低地址可用空闲区间（绕开钉住区间，互不重叠，载荷字节原样保全），并同步重定位全部根集、对象强引用槽位与弱引用目标地址。
- **弱引用自动清理**：弱引用不阻止目标被回收；目标被回收后弱引用自动清零（`WEAK_GET` 返回 `alive: false`），绝不返回陈旧或复用地址。
- **自动压缩重试**：`ALLOC` 若因碎片或未回收垃圾导致无足够连续空闲块，须先完成当前周期并执行一次完整标记-压缩再重试分配，仅当压缩后仍无足够连续空间才拒绝返回 `ok: false`。

## 命令入口与脚本协议

```bash
make all
make test
make asan
./compactgc run <ops.txt>
./compactgc bench
```

`ops.txt` 指令（每行一条，忽略空行与 `#` 注释）：
- `INIT <heap_bytes>`：初始化指定字节大小的空托管堆
- `ALLOC <root_name> <size_bytes> <num_fields> <tag>`：分配对象并绑定到命名根 `<root_name>`（若 `<root_name>` 为 `-` 则仅作为临时根 `last` 供下步挂接；实际可由 `ROOT_SET` 管理）
- `ROOT_SET <name> <src_root>` / `ROOT_DEL <name>`：复制/删除命名根
- `SET_FIELD <parent_root> <slot> <child_root_or_null>`：将 `<parent_root>` 的第 `<slot>` 槽指向 `<child_root>`（`null` 表示置空；若 `<parent_root>` 为 `parent.slot` 风格可直接通过根访问）
- `PIN <root>` / `UNPIN <root>`：钉住/解除钉住目标对象（不可移动）
- `WEAK_NEW <wname> <root>` / `WEAK_GET <wname>`：创建弱引用 / 读取弱引用状态与当前 `addr`/`tag`
- `GC_START` / `GC_STEP <budget>` / `GC_FULL`：启动增量标记 / 增量推进 / 执行完整标记压缩
- `CHECK <root>`：输出该根指向对象的 `alive`、`addr`、`size`、`tag`、`pinned` 与各槽位目标校验
- `STATS`：输出堆健康摘要 JSON（`live_objects`、`used_bytes`、`free_bytes`、`max_free_block`、`dangling_refs`、`corrupted_payloads`、`pinned_moves`、`gc_cycles`、`compactions`、`digest`）

## 性能门槛

- `./compactgc bench`：2 MiB 连续堆、80,000 次混合变长分配、增量写屏障对抗变异、128 钉住对象、4,000 弱引用与碎片化大块申请，要求 `ok == true`、`dangling_refs == 0`、`corrupted_payloads == 0`、`pinned_moves == 0`、`oom_false_positives == 0`、`seconds <= 0.55`、峰值 RSS `<= 64 MiB`。
