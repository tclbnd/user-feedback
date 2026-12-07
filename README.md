# outliercb

规范：Envoy Outlier detection、Circuit breaking 及配置项 `outlier_detection`、`retry_budget`。

## CLI

```bash
python3 -B outliercb_check.py <input.json> [input.json ...]
python3 -B -m unittest discover -s tests
```

无参数退出 `2`，文件、JSON 或 Schema 有错退出 `1`，其余退出 `0`。

## 输入

- `{name:str,hosts:[str],config:object={},events:[Event]}`。名称和主机列表非空，主机不重复。
- `Event` 共用 `{t:int,type:str}`，`t` 为非负、非递减毫秒数。
- `response` 带 `{host:str,status:int 100..599,count:int=1}`。
- `local` 带 `{host:str,result:"success"|"connect_failed"|"timeout"|"reset",count:int=1}`。`count` 为正整数。
- `interval` 和 `retry_done` 无附加字段。`retry` 带 `{active_requests:int,pending_requests:int=0}`，均非负。

## config 默认值

- `consecutive_5xx=5,consecutive_local_origin_failure=5,split_external_local_origin_errors=false`。
- `base_ejection_time_ms=30000,max_ejection_time_ms=300000,max_ejection_percent=10`。
- `success_rate_minimum_hosts=5,success_rate_request_volume=100,success_rate_stdev_factor=1900`。
- `retry_budget_percent=20.0,min_retry_concurrency=3`。百分比范围 0..100。

## 输出

- 参数序 JSON 数组 `[{file:str,name:str,valid:bool,error:str|null,result:object|null}]`。
- `ejections:[{t,host,reason,ejection_count,duration_ms}]`，`denied:[{t,host,reason,cause}]`，`unejections:[{t,host}]`。
- `success_rate_rounds:[{t,qualified_hosts,mean,stdev,threshold}]`，统计值为四位小数或 `null`。
- `retries:[{t,allowed:bool,limit,active_retries}]`。活跃重试数为判定后的值。
- `hosts:[{host,ejected:bool,ejection_count,consecutive_5xx,consecutive_local_origin_failure}]` 按输入顺序。
- `reason` 为 `consecutive_5xx`、`consecutive_local_origin_failure` 或 `success_rate`。
- `cause` 为 `MAX_EJECTION_PERCENT` 或 `LAST_HEALTHY_HOST`。
