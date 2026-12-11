# rangedel

零外部依赖多版本有序段范围删除墓碑碎片化、快照隔离与双向跳越遍历引擎（C++17，标准库实现）。

## 构建与运行

```bash
make all
make test
make asan
./rangedel run <script.txt>
./rangedel bench
```

## 语义规范

- **版本与范围删除模型**：
  - 每次 `PUT <key> <val>`、`DEL <key>` 与 `RANGE_DEL <start> <end>` 按执行顺序分配全局严格递增的序号 `seq`（从 `1` 开始）；
  - `RANGE_DEL <start> <end>` 要求字典序满足 `start < end`（半开区间 `[start, end)`），逻辑上覆盖所有满足 `start <= key < end` 且写入序号小于该墓碑序号的键，**绝不影响 `key == end` 或序号更大的后续写入**；
  - 对任意键 `k` 在读序号 `read_seq` 下的可见性：
    - 找 `k` 满足 `entry.seq <= read_seq` 的最新点记录（`PUT` 或 `DEL`），记为 `latest`；
    - 找覆盖 `k`（即 `start <= k < end`）且 `tomb.seq <= read_seq` 的全部范围删除墓碑中的最大序号，记为 `max_tomb_seq`（若无则为 `0`）；
    - 若 `latest` 不存在、或 `latest.op == DEL`、或 `latest.seq < max_tomb_seq`，则 `k` 不可见（`found: false`）；否则 `k` 存活且值为 `latest.val`。
- **碎片化索引与压缩（`COMPACT`）**：
  - 引擎需将所有范围删除墓碑按端点切分为互不相交的原子子区间以实现高效二分定位；
  - `COMPACT` 在压缩清理冗余旧版本与失效范围墓碑时，必须完整保留当前状态及所有活跃只读快照（已 `SNAPSHOT` 且未 `RELEASE_SNAP`）可见的每一个历史点版本与必要范围墓碑，确保任意活跃快照压缩前后读结果完全一致；
  - 无活跃快照时，`COMPACT` 应彻底清除被更新写入或范围墓碑完全覆盖的死版本以及不再遮蔽任何留存版本的过期范围墓碑。
- **脚本指令集（`<script.txt>`）**：
  - 忽略空行与 `#` 注释行；键与值为不含空白的可见 ASCII 字符串：
  - `PUT <key> <val>`、`DEL <key>`、`RANGE_DEL <start> <end>`；
  - `SNAPSHOT <id>`（整数 `>= 1`，不得重复活跃）：输出 `{"op":"snapshot","id":ID,"seq":S}`；
  - `RELEASE_SNAP <id>`；
  - `GET <key>` / `GET_AT <id> <key>`：输出 `{"op":"get"|"get_at",...,"key":"k","found":true|false,"value":"v"}`；
  - `SCAN <start> <end>` / `SCAN_AT <id> <start> <end>`（闭区间 `[start, end]`，要求 `start <= end`，按 key 字典序升序）：输出 `{"op":"scan"|"scan_at",...,"count":C,"items":[["k","v"],...]}`；
  - `REV_SCAN <start> <end>` / `REV_SCAN_AT <id> <start> <end>`（闭区间 `[start, end]`，要求 `start <= end`，按 key 字典序降序）：输出 `{"op":"rev_scan"|"rev_scan_at",...,"count":C,"items":[["k","v"],...]}`；
  - `COMPACT`：执行段内版本与墓碑压缩，并重建原子碎片化范围墓碑索引；
  - `STATS`：输出 `{"op":"stats","seq":S,"live_keys":K,"point_versions":V,"range_tombstones":T,"fragments":F}`；
  - 遇到缺失文件、空脚本、非法指令、未知或重复快照 ID、`RANGE_DEL` 满足 `start >= end`、`SCAN`/`REV_SCAN` 满足 `start > end` 或非法调用参数时，返回退出码 `1` 输出 `{"ok":false,"error":"INVALID"}`。

## 性能基准（`./rangedel bench`）

执行 100,000 次混合点写入、单键删除、重叠/嵌套范围删除、多轮活跃快照保护下的 `COMPACT` 以及正/反向区间扫描交叉核验，输出单行 JSON：

```json
{"op":"bench","ok":true,"ops":100000,"live_keys":...,"invariants_ok":true,"checksum":"...","seconds":0.06,"peak_rss_bytes":16000000}
```

要求 `ok == true`、`ops == 100000`、`invariants_ok == true`、`seconds <= 0.45`、峰值 RSS `<= 48 MiB`，`make test` 与 `make asan` 零告警。
