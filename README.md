# bgproute — BGP-4 最佳路径决策与路由反射求值

纯 Python 3.9+ 标准库实现，遵循 RFC 4271 §9.1（决策过程）与 RFC 4456（BGP Route Reflection），只处理 IPv4 单播。

## CLI 契约

```bash
python3 -B bgproute_check.py <input1.json> [input2.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并退出码 `2`；stdout 为 JSON 数组，每个输入对应 `{"file": str, "name": str, "valid": bool, "error": str|null, "results": [...]|null}`。
- JSON 非法、文件缺失或不满足 Schema（IP 非法、枚举值越界、路由 `id` 重复、未知 `op`）时该报告 `valid: false`、整体退出码 `1`；全部合法退出码 `0`。

## 输入 Schema

顶层：`name`、`operations`、`router`、`igp`。
- `router`：`asn`（int）、`router_id`（IPv4）、`cluster_id`（IPv4，默认 `null`）、`local_addresses`（本机地址列表，默认 `[]`）、`always_compare_med`（默认 `false`）。
- `igp`：`{"<next_hop>": metric}`，未列出的下一跳视为不可达。
- 路由 `Route`：`id`、`peer_ip`、`peer_router_id`、`peer_type`（`ebgp`/`ibgp`）、`peer_role`（`client`/`non_client`，默认 `non_client`，仅 iBGP 有意义）、`local_pref`（默认 100）、`as_path`（`[{"type": "seq"|"set", "asns": [int]}]`，默认 `[]`）、`origin`（`igp`/`egp`/`incomplete`，默认 `igp`）、`med`（缺失或 `null` 按 0）、`next_hop`、`originator_id`（默认 `null`）、`cluster_list`（默认 `[]`）。
- 操作：`{"op": "best", "routes": [Route]}` 与 `{"op": "advertise", "route": Route, "to": {"peer_ip": str, "type": "ebgp"|"client"|"non_client"}}`。

## 行为约定

- 先剔除不可用路由，原因按检查顺序取第一个：`AS_LOOP`、`ORIGINATOR_LOOP`、`CLUSTER_LOOP`（RFC 4456 §8）、`NEXT_HOP_SELF`、`NEXT_HOP_UNREACHABLE`。
- 余下路由按 RFC 4271 §9.1.2.2 逐级淘汰：`local_pref` 高、AS_PATH 短、`origin` 低、MED 低（比较范围由 `always_compare_med` 决定）、eBGP 优于 iBGP、IGP 度量低、BGP Identifier 低、`cluster_list` 短、`peer_ip` 低；AS_PATH 长度、BGP Identifier 与 `cluster_list` 的含义按 RFC 4271 §9.1.2.2 与 RFC 4456 §9。IPv4 地址按数值比较。
- `ranking` 为反复选出最佳并移除后的顺序；`decided_by` 为首轮选出最佳时集合缩到一条的步骤名：`only_route`、`local_pref`、`as_path`、`origin`、`med`、`peer_type`、`igp_metric`、`router_id`、`cluster_list`、`peer_address`、`input_order`。
- `advertise`：发往学到该路由的同一邻居为 `SPLIT_HORIZON`；发往 eBGP 时在 AS_PATH 首部加入本机 AS 并去掉 `originator_id` 与 `cluster_list`；iBGP 之间的反射许可与属性改写按 RFC 4456 §8，未配置 `cluster_id` 时以 `router_id` 作为 Cluster ID。

## 输出

- `best`：`{"op": "best", "best": str|null, "decided_by": str|null, "ranking": [id], "rejected": [{"id", "reason"}]}`，`rejected` 保持输入顺序。
- `advertise`：允许时 `{"op", "advertise": true, "reason": null, "as_path", "originator_id", "cluster_list"}`；拒绝时 `{"op", "advertise": false, "reason": "SPLIT_HORIZON"|"IBGP_NON_CLIENT"}`。
