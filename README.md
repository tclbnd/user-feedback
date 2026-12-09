# mqttstream

离线解析多路复用的 MQTT 5.0 通信记录。使用 C11 和 POSIX 文件接口，无第三方库。外层是回放专用封装。内层采用 [OASIS MQTT 5.0](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html) 报文格式。

```bash
make all
./mqttstream parse <capture|-> [--chunk-size N | --rand-chunk SEED MAX]
./mqttstream bench
make test
make asan
```

## 多连接封装

每帧头为八个字节。整数使用大端字节序，帧体仅表示切片。

| 字节 | 含义 |
| --- | --- |
| 0–1 | 固定魔数 `MQ` |
| 2 | 标志，最低位表示本连接结束，其余位须为零 |
| 3 | 保留且须为零 |
| 4–5 | 连接编号，范围 0 至 63 |
| 6–7 | 外层帧体字节数，允许零长度 |

每帧的内容依次追加给该连接。一个报文可以跨多帧，一个帧体可以包含多条报文，同一连接的帧之间可以穿插任意其他连接。输出在报文或帧结束时按可确定的先后顺序逐条写出。同一记录的事件内容、字节序列及退出码在默认读取、`--chunk-size 1` 和 `--rand-chunk SEED MAX` 下完全一致。单次读取上限 N 或 MAX 是 1 至 65536，随机种子为 0 至 4294967295。`-` 从标准输入回放，能够在输入仍打开时输出已确定的事件和错误。

## MQTT 报文

支持 `CONNECT`、`PUBLISH`、`SUBSCRIBE`、`PINGREQ`、`DISCONNECT`。记录可从连接中途开始，不依赖已见 CONNECT，也不要求客户端和服务端握手或维护订阅路由。`DISCONNECT` 是记录中的普通事件，连接流的实际结束由外层控制。

- 固定报头保留位须符合报文类型。除 PUBLISH 与 SUBSCRIBE 外低四位须全零，SUBSCRIBE 须为二。PUBLISH 的 QoS 只能为零、一、二，QoS 为零时 DUP 须为零。报头类型或标志错误分别为 `BAD_TYPE`、`BAD_FLAGS`。
- 剩余长度、属性长度、属性标识和变长属性值使用 MQTT 最短变长编码，最多四字节。剩余长度编码不合法为 `BAD_REMAINING_LENGTH`，合法但超出 65536 字节为 `PACKET_TOO_LARGE`，完整读出报头时即拒收，不等待报文体。超限内容的大小不应增加驻留内存。
- 属性段受自己的声明范围限制，各报文接受标准允许的属性标识和值类型。属性区越界或长度编码错误为 `BAD_PROPERTY_LENGTH`，非法标识或在当前报文不允许的标识为 `BAD_PROPERTY_ID`，重复唯一属性为 `DUPLICATE_PROPERTY`，值越界、非法或编码错误为 `BAD_PROPERTY_VALUE`。用户属性可重复，订阅标识仅在 PUBLISH 中允许重复。认证数据需要对应认证方法。Will 属性段独立校验。
- UTF-8 字段采用有效的最短编码，拒绝空字符、控制字符、代理项及非字符。PUBLISH、Will 与响应主题使用非空主题名，禁止通配符，回放不依靠会话别名补足空主题。SUBSCRIBE 主题过滤允许层级通配符，单层通配符必须独占一层，多层通配符必须独占最后一层。共享订阅需要非空且不含通配符的分组名及完整过滤器，不允许设置 No Local。非法主题名、过滤器分别报告 `BAD_TOPIC`、`BAD_FILTER`，响应主题位于属性中时报告 `BAD_PROPERTY_VALUE`。
- CONNECT 校验协议名和版本、连接标志、客户标识、属性和由标志决定的 Will 与认证字段。QoS 非零的 PUBLISH 和 SUBSCRIBE 需要非零报文标识，否则为 `BAD_PACKET_ID`。SUBSCRIBE 至少含一个过滤器并逐项校验订阅选项。PINGREQ 无报文体。DISCONNECT 无正文时原因默认为零，单独的合法原因字节可省略属性长度。其余报文体错误分别为 `BAD_CONNECT`、`BAD_SUBSCRIBE`、`BAD_PINGREQ`、`BAD_DISCONNECT`。

## Output

`parse` 输出无额外空格的逐行 JSON，字段顺序如下。

| 事件 | 字段，按输出次序 |
| --- | --- |
| connect | `conn,type,keepalive,properties`。properties 是报文和 Will 的属性项总数。 |
| publish | `conn,type,qos,id,properties,bytes,hash`。QoS 为零时 id 为零，bytes 与 hash 仅针对消息负载。摘要是十六位小写十六进制的 64 位 FNV-1a。 |
| subscribe | `conn,type,id,properties,topics`。topics 为完整过滤器个数。 |
| pingreq | `conn,type` |
| disconnect | `conn,type,reason,properties` |
| fin | `conn,type`。正常处理对应结束帧后输出。 |
| error | `conn,type,code`。一个连接首次出错即隔离，后续帧内容忽略，其他连接继续。 |
| frame_error | `type,code`。魔数错误、外层保留位非零、连接号越界、外层帧截断分别为 `BAD_MAGIC`、`BAD_OUTER_FLAGS`、`BAD_CONN`、`TRUNCATED_FRAME`，读取出错使用 `READ_ERROR`。 |

外层帧错误终止整个回放并退出 1，已输出事件保留。一个连接在结束帧中仍有内层残片时报告 `TRUNCATED_PACKET`。输入正常耗尽时，各尚有残片的存活连接按连接号递增报告同一错误，其他连接不自动补 `fin`。只有内层错误的回放退出 0。命令参数错误或无法打开输入时向标准错误写诊断并退出 1。

## Benchmark

`bench` 使用同一解码通路回放横跨全部 64 槽、至少 32 MiB 的内层数据，可静默计数。输出 `{ok,bytes,events,seconds,mib_per_sec}`，吞吐按内层数据大小计。正常版须达到 150 MiB/s，峰值驻留内存须不超过 16 MiB。`make asan` 使用 ASan 与 UBSan，须全绿且无告警。
