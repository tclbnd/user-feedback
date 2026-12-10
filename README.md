# s3fifo

抗顺序扫描自适应变长页面缓存引擎（S3-FIFO + 幽灵队列 + 嵌套钉住页 + 动态在线缩放，C++17）。

## 核心架构与契约

缓存以字节为容量单位（`cap_bytes > 0`），维护三条 FIFO 队列与索引表：
- **Small 队列**：目标字节上限 `small_cap = max<uint64_t>(1, cap_bytes / 10)`；未命中幽灵队列的新页进入 Small 头部（初始频次 `freq = 0`）。
- **Main 队列**：存放从 Small 晋升（`freq > 0`）或命中幽灵队列二次进入的热页，采用带 2-bit 饱和计数（上限 3）的时钟二次机会淘汰。
- **Ghost 幽灵队列**：仅保存从 Small 队列以 `freq == 0` 驱逐的页键名（不占数据字节），条目上限 `ghost_cap`（默认 `cap_bytes / 512`，至少 `64`）；再次写入命中 Ghost 的键时移除 Ghost 记录并直接进入 Main 头部。

操作语义：
- `INIT <cap_bytes> [ghost_cap]`：初始化空缓存并设置字节容量与幽灵队列条目上限。
- `GET <key>`：命中则 `freq = min(freq + 1, 3)`（不移动队列位置），返回命中状态与当前值。
- `PUT <key> <size_bytes> <val>`：
  - 若 `key` 已存在：检查变更后的字节需求；若即便驱逐所有其他非钉住页仍超出 `cap_bytes`，原子拒绝（`admitted=false`）且原状态不变；否则更新值与字节并令 `freq = min(freq + 1, 3)`，按需驱逐至 `used_bytes <= cap_bytes`。
  - 若 `key` 不存在：同样先保证驱逐所有可回收非钉住页后能容纳 `size_bytes`，否则原子拒绝（`admitted=false`）；准入时查 Ghost 决定进 Main 或 Small，再驱逐至不超额。
- `DEL <key>`：若不存在或当前 `pin_count > 0` 返回 `ok=false`；否则删除释放字节，并按需触发缩容遗留的补偿驱逐。
- `PIN <key>` / `UNPIN <key>`：支持嵌套引用计数；`pin_count > 0` 的页在任何驱逐或 `RESIZE` 中绝不可被淘汰；当 `UNPIN` 使 `pin_count` 归零且当前 `used_bytes > cap_bytes` 时立即触发补偿驱逐。
- `RESIZE <new_cap_bytes>`：在线调整总字节上限与 `small_cap`，立即驱逐非钉住页直至 `used_bytes <= new_cap_bytes` 或缓存中仅余钉住页（绝不死循环，绝不驱逐钉住页）。
- `STATS` / `DUMP`：输出当前状态与按 key 升序快照摘要。

## 命令入口

```bash
make all
make test
make asan
./s3fifo run <ops.txt>
./s3fifo bench
```

## 输出格式与性能目标

- `./s3fifo run <ops.txt>`：逐条输出 `GET`/`PUT`/`DEL`/`PIN`/`UNPIN`/`RESIZE`/`STATS`/`DUMP` 的单行 JSON（含 `used_bytes`、`pinned_bytes`、`cap_bytes`、`pin_violations`、`cap_violations`、`digest`）。
- `./s3fifo bench`：4 MiB 容量、400,000 请求（Zipf 热工作集 + 3 轮 120,000 一次性冷扫描 + 嵌套钉住页 + 2 次在线缩放），要求 `ok == true`、`hot_hit_rate >= 0.78`、`pin_violations == 0`、`cap_violations == 0`、`seconds <= 0.55`、峰值 RSS `<= 64 MiB`。
