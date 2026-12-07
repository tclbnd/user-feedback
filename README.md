# hessianbin

## 运行

`python3 -B hessianbin_check.py [--json] fixture.json`
需要 Python 3.9+，仅用标准库。

## 回放

- `{"op":"encode","value":值}` 返回 `{"hex":"..."}`，采用最短适用形式。
- `decode`、`inspect` 读入 `hex` 字符串，均输出 `value`。
- `inspect` 另含 `bytes`、`ref_count`、`class_count`、`type_count`。

## 值

- JSON 标量和数组直接作值，普通对象可编码为无类型 Map。
- `{"$long":整数}`、`{"$binary":"十六进制"}` 保留协议值类型。
- `{"$double":"nan"}` 也可用 `inf` 或 `-inf`。
- 带类型列表用 `{"$list":[值],"type":"名称"}`。
- Map 用 `{"$map":[[键,值]]}`，可选 `type`，按对保留内容和顺序。
- 实例用 `{"$object":"类名","fields":[["字段名",值]]}`。
- `{"$ref":索引}` 表示回指，索引从 0 开始。
- 特殊对象的字段如上。每份夹具处理单个完整协议值。

成功退出 0。错误输出 `{"error":"CODE"}`，退出 1。用法错误退出 2。
`INVALID_FIXTURE / INVALID_VALUE / TRUNCATED / TRAILING_BYTES / UNKNOWN_TAG`
`INVALID_REF / UNKNOWN_CLASS / UNKNOWN_TYPE / INVALID_UTF8`

测试 `python3 -B -m unittest discover -s tests`
[Hessian 2.0 序列化规范](https://hessian.caucho.com/doc/hessian-serialization.html)
