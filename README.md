# gpxtrack 航迹报告

运行 `python3 -B gpxtrack_check.py fixtures/river.gpx`，用 Python 3.9+ 标准库读取一份 GPX 1.1。输入是设备原始导出文件。每条 track、每段 segment 均按文件顺序输出，段内序号从 0 开始。命令参数 `--max-speed` 为米每秒，默认 30，`--elevation-threshold` 和 `--tolerance` 为米，默认 3 和 15。参数接受有限非负数。里程报告采用 6371008.8 米的平均地球半径。可以用 `summarize(xml, max_speed, elevation_threshold, tolerance)` 从 Python 调用同一入口。

## Output

根对象的 `tracks` 是列表。每条轨迹有名称 `name`、分段 `segments` 和轨迹级 `distance_m`、`ascent_m`、`descent_m`。每段也有这三个统计字段，单位为米，保留到小数点后三位。段报告的 `raw` 是原始点数，`kept` 列出参与统计的点，`simplified` 列出可用于画线的点。两个索引列表保持原始段内顺序。未命名轨迹的名称为空字符串。

`rejected` 按段内顺序列出被排除的点，每项含 `index` 和 `reason`。原因字段分别用 `coordinate`、`elevation`、`timestamp`、`time`、`speed` 表示点位置、点高程、点时间格式、时间顺序或速度有问题。高程和时间可以缺省。文档或参数整体无法读取时输出一个带 `error` 的对象并退出 1，正常报告退出 0。本地自测用 `python3 -B -m unittest discover -s tests`。
