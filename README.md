# dhcplease · DHCPv4 租约服务端

按 [RFC 2131](https://www.rfc-editor.org/rfc/rfc2131) 回放单台 DHCPv4 服务端的租约状态机。地址分配与报文处理见 §3.1、§4.3.1–§4.3.5，客户端状态与 T1/T2 见 §4.4.5。

## 命令行

```bash
python3 -B dhcplease_check.py <case1.json> [case2.json ...]
python3 -B -m unittest discover -s tests
```

stdout 为按参数顺序排列的 JSON 数组。无参数打印用法并退出 `2`，全部合法退出 `0`，任一文件、JSON 或 Schema 错误退出 `1`。

## 输入

- 顶层含非空字符串 `name`、`server_id`（点分 IPv4）、非空数组 `subnets` 与 `events`，可选 `static`（默认 `[]`）、`offer_hold`（默认 `60`）、`decline_hold`（默认 `600`）。时长单位为秒，均为正整数。
- `subnets[]` 含 `cidr`（规范 CIDR，前缀不超过 30，网段互不重叠）、`pool: [首地址, 末地址]`（网段内升序主机地址）、`lease_time`（默认 `3600`）。
- `static[]` 每项为 `{mac, ip}`，MAC 与地址各自唯一，地址落在某个网段内且不等于 `server_id`。
- `events[]` 含 `t`（非负整数，不递减）、`type`、`mac`（冒号分隔 6 字节，输出转小写），以及可选的 `requested_ip`、`server_id`、`ciaddr`。`type` 取 `DISCOVER`、`REQUEST`、`RELEASE`、`DECLINE`、`STATUS`，前两种须带已配置网段的 `net`。
- `REQUEST` 只接受三种组合：`server_id` 加 `requested_ip`、仅 `requested_ip`、仅 `ciaddr`。`RELEASE` 须带 `ciaddr`，`DECLINE` 须带 `requested_ip`。

## 口径

- 每个事件处理前先回收到期时刻不晚于 `t` 的租约、预留与隔离。T1、T2 分别取租期的 1/2 与 7/8，向下取整到秒。
- 静态绑定优先于动态池，动态池按地址升序取可用地址。被 `DECLINE` 的地址隔离 `decline_hold` 秒。

## 输出

- 报告含 `file: str`、`name: str`、`valid: bool`、`error: str|null`、`results`、`leases`、`offers`、`quarantine`。输入无效时填错误说明，后四项均为 `null`。
- `results` 与事件一一对应，每项含 `type`、`mac`、`reply`、`ip`、`lease_time`、`t1`、`t2`、`expires`、`phase`，时刻均为绝对秒数，无值为 `null`。
- `reply` 取 `OFFER`、`ACK`、`NAK`、`IGNORED`、`RELEASED`、`DECLINED`、`STATUS`。`phase` 只在 `STATUS` 中填写，取 `NONE`、`BOUND`、`RENEWING`、`REBINDING`。
- `leases` 每项 `{ip, mac, start, t1, t2, expires}`，`offers` 每项 `{ip, mac, until}`，`quarantine` 每项 `{ip, until}`，三者均按地址升序。
