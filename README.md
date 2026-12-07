# nmea0183 遥测回放

运行 python3 -B nmea0183_check.py fixtures/harbor.nmea。接收器原始日志按字节读入，支持 LF 和 CRLF，文件末行可直接结束。也可以把同一份文件的 bytes 交给 scan(raw)。界面使用原文件行号定位问题，空行也占行号。能读的文件退出 0 并返回完整 JSON 报告，文件读取失败退出 1 并返回 {"error":"INPUT"}。

## Output

navigation 数组按行收录导航记录。共同字段 line、type、talker 是一基行号、句型和发送端代号。GGA 输出 time、quality、has_fix、lat、lon、altitude_m；RMC 输出 time、date、mode、has_fix、lat、lon、speed_knots、course_deg；VTG 输出 mode、valid、course_deg、speed_knots、speed_kmh，该句型提供航迹和速度。时间、日期和模式沿用设备原文，位置以十进制度表示并保留至小数点后九位，缺值在 JSON 中表示为 null。角度、海里每小时、公里每小时及海拔米数由字段名区分。

ais 数组按完成顺序收录消息，项内 type 是句型全名，lines 是使用的行号列表，channel 是原始频道字符串，seq 是顺序识别号字符串，缺失为 null。bits 是去掉填充后的 0/1 字符串，bit_length 为字符数。此层把有效载荷交给下游，业务位域由另一模块读取。

issues 数组按行号排序，每项是 line 和 error。帧格式及校验失败分别为 FRAME、CHECKSUM，导航或分片字段无效为 FIELD。AIS 装甲、填充、分片顺序及未完消息分别是 AIS_PAYLOAD、AIS_FILL、AIS_SEQUENCE、AIS_INCOMPLETE。未完消息定位到开头，其他问题定位到当前行。格式可读的其他句型可以略过。

fixtures 含港区接收、断锁和损坏行回放。现有测试用 python3 -B -m unittest discover -s tests 运行。
