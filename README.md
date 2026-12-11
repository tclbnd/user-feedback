# hotpatch — 零依赖高并发缓存路由服务运行态诊断与原地热修引擎

## 概览

`hotpatch` 是纯 Python 3 零外部依赖的高并发分片缓存、连接池与在线热配置路由服务引擎，包含核心服务运行时 `hotpatch.service.ServiceRuntime` 与命令行审计/压测工具。

## 运行与测试

```bash
python3 -m hotpatch audit --suite all
python3 -m hotpatch audit --suite deadlock|memory|pool|singleflight|reload
python3 -m hotpatch bench
python3 -m unittest discover -s tests
```

## 公开运行时契约（`hotpatch.service.ServiceRuntime`）

### 1. 分片缓存与有界回收
- 构造参数：`ServiceRuntime(num_shards=4, max_entries_per_shard=256, pool_size=8, max_audit_records=512)`
- `put(key: str, value: str, ttl: float = 60.0, now: float | None = None) -> None`
- `get(key: str, now: float | None = None) -> str | None`
- `shard_of(key: str) -> int`
- 约束：
  - 写入与淘汰须主动清理已过期条目与超出 `max_entries_per_shard` 的最久未访问条目，确保任意时刻单分片驻留条目数不超过 `max_entries_per_shard`；
  - 审计记录与内部回调/监听状态必须严格有界（总记录数不超过 `max_audit_records`），不得随写入总量无限膨胀。

### 2. 跨分片原子迁移（无死锁）
- `transfer_shard(src: int, dst: int, key: str) -> bool`
- 将分片 `src` 中的 `key` 原子迁移到分片 `dst` 并返回是否迁移成功（键不存在返回 `False`；`src == dst` 时不得自锁重入异常，存在返回 `True` 否则 `False`）；
- 跨不同分片加锁必须遵循严格全序规则，确保任意并发双向迁移 `(src -> dst)` 与 `(dst -> src)` 绝不发生死锁，且迁移期间跨分片总条目数保持守恒。

### 3. 连接池租借与异常路径零泄漏
- `execute_with_conn(payload: dict, handler) -> dict`
- 从容量为 `pool_size` 的连接池申请租约（超限超时抛出 `TimeoutError`），调用 `handler(conn_id, payload)` 并返回结果；
- 无论 `handler` 正常返回还是抛出任何异常（如 `ValueError`、`RuntimeError`），已借出的连接槽位必须无条件归还，保证异常请求后空闲槽位 `pool_available()` 精确恢复至 `pool_size`。

### 4. 冷键单飞回源（Singleflight）与非阻塞读
- `get_or_load(key: str, loader, ttl: float = 60.0) -> str`
- 若缓存命中未过期则直接返回；若未命中则调用 `loader(key)` 回源并写入缓存；
- 约束：
  - 多个并发线程同时穿透同一个未命中冷键时，同一时刻最多仅触发一次底层 `loader(key)` 调用，其余并发等待者共享该次回源结果（若 `loader` 抛异常，须唤醒所有等待者并传播异常，不得永久死等）；
  - 执行 `loader(key)` 期间**严禁持有分片互斥锁**，确保同一分片上的其他热键 `get()` 在慢回源进行期间仍可低延迟并发完成。

### 5. 配置热更新原子无撕裂
- `reload_config(version: int, weights: dict[str, float], rate_limit: int) -> None`
- `read_config_snapshot() -> tuple[int, dict[str, float], int]`
- 校验规则：`version` 为正整数、`rate_limit > 0`、`weights` 非空且所有值 `>= 0` 且总和满足 `abs(sum(weights.values()) - 1.0) <= 1e-9`（非法配置抛出 `ValueError` 且不得破坏当前生效配置）；
- 任意高频并发热更新与读取期间，`read_config_snapshot()` 返回的 `(version, weights, rate_limit)` 必须来自同一完整快照，绝不出现版本号与权重或限流配额新旧混杂、或 `sum(weights.values())` 偏离 `1.0` 的撕裂读。

## 命令行输出与错误处理

1. `python3 -m hotpatch audit --suite <name>`（`name` 为 `all | deadlock | memory | pool | singleflight | reload`）：
   - 成功且所有检查通过退出码 `0`，否则退出码 `1`，输出单行 JSON：
     `{"op":"audit","ok":B,"suite":"...","deadlock_free":B,"bounded_memory":B,"pool_leak_free":B,"singleflight_ok":B,"atomic_reload_ok":B,"details":{...}}`
2. `python3 -m hotpatch bench`：
   - 执行五合一高并发运行态综合基准，成功退出码 `0` 输出单行 JSON：
     `{"ok":true,"deadlock_free":true,"bounded_memory":true,"pool_leak_free":true,"singleflight_ok":true,"atomic_reload_ok":true,"checksum":"<16hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、五项运行态指标全 `true`、连续执行 `checksum` 一致、`seconds <= 0.45`、峰值 RSS `<= 96 MiB`。
3. 任何非法参数、多余参数或未知子命令：退出码 `1`，输出 `{"ok":false,"error":"INVALID"}`。
