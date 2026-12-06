# s3life · S3 生命周期求值

依据 S3 用户指南 Lifecycle configuration elements、Transitioning objects、Examples of S3 Lifecycle configuration 与 API `PutBucketLifecycleConfiguration`。

## 命令行

```bash
python3 -B s3life_check.py <input1.json> [input2.json ...]
```

输出按参数顺序的 JSON 数组。无参数退出 `2`，全部合法退出 `0`，任一文件不可读、JSON 或 Schema 无效退出 `1`。

## 输入

- 顶层：非空 `name`、非负整数 `eval_day`、布尔 `versioned`（默认 `true`）、非空 `rules`、`objects` 与 `uploads`（默认空数组）。
- 规则沿用 API 字段：`ID` 唯一，`Filter` 平铺 `Prefix`、`Tags[{Key,Value}]`、`ObjectSizeGreaterThan`、`ObjectSizeLessThan`，动作为 `Expiration`、`Transitions`、`NoncurrentVersionExpiration`、`AbortIncompleteMultipartUpload`。违反 API 规则约束即 Schema 无效。
- 版本含 `Key`、`VersionId`、`Created`、`Size`、`StorageClass`（默认 `STANDARD`）、`Tags`（对象）、`DeleteMarker`（默认 `false`）、`ClassSince`（入当前级之日，默认 `Created`）；同 `Key` 的 `Created` 互异，最大者为当前版本。
- 上传含 `Key`、`UploadId`、`Initiated`，时间均为整数日。

## 自定义约定

- 存储级由贵到廉：`STANDARD`、`INTELLIGENT_TIERING`、`STANDARD_IA`、`ONEZONE_IA`、`GLACIER_IR`、`GLACIER`、`DEEP_ARCHIVE`，只能向后转换。
- 转出前最少停留：两种 IA 30 天，`GLACIER_IR`/`GLACIER` 90 天，`DEEP_ARCHIVE` 180 天，其余 0；`Size` 小于 131072 不转换。
- `eval_day - 起点 >= 天数` 即到期；非当前版本起点为紧邻较新版本的 `Created`，非当前删除标记也计入版本数。
- 删除标记按大小 0、无标签过滤，只由 `ExpiredObjectDeleteMarker` 按输入状态清理；上传只按 `Prefix` 匹配。
- 多条规则得出同一动作时，`rule` 取生效日最早者，同日取 `ID` 字典序最小者。

## 输出

报告含 `file`、`name`、`valid`、`error`、`versions`、`uploads`、`counts`，输入无效时 `error` 非空、后三项为 `null`。

`versions` 按 `Key` 升序、同 `Key` 按 `Created` 降序，项含 `key`、`version_id`、`action`（`none`/`transition`/`add_marker`/`delete`）、`storage_class`（仅转换时为目标级）、`rule`（无动作时为 `null`）。版本化桶当前版本过期为 `add_marker`。`uploads` 按 `Key`、`UploadId` 升序，项含 `key`、`upload_id`、`action`（`abort`/`none`）、`rule`。`counts` 固定含 `delete`、`add_marker`、`transition`、`abort`。
