# purlspec · 制品坐标规范化与去重

依据 purl-spec（ECMA-427）的 Package URL 语法、类型规则与规范串形式，百分号编码见 RFC 3986 §2.1–§2.3。

## 命令行

```bash
python3 -B purlspec_check.py <batch1.json> [batch2.json ...]
python3 -B -m unittest discover -s tests
```

按参数顺序输出 JSON 数组；无参数退出 `2`，全部文件合法退出 `0`，任一文件不可读、非 JSON 或结构无效退出 `1`。单条 PURL 解析失败只记在该条，不影响退出码。

## 输入

- 顶层只含 `name`（非空字符串）与 `purls`（非空字符串数组，至多 5000 项）。

## 约定

- 形式为 `pkg:type/namespace/name@version?qualifiers#subpath`；`pkg` 不区分大小写，其后多余的 `/` 忽略。
- `type` 由字母、数字与 `.+-` 组成且不以数字开头，输出小写。
- namespace 中的 `@`（npm 作用域）可不编码；version 中的 `@`、`/` 必须编码。
- `pypi` 不带 namespace，name 小写且 `_` 换成 `-`；`npm`、`golang`、`github`、`bitbucket`、`composer` 的 namespace 与 name 小写；`maven` 必须带 namespace；其余类型保持原样。
- qualifier 键不区分大小写，由 `[a-z0-9._-]` 组成且不以数字开头，不得重复；值为空的项丢弃。
- subpath 去掉首尾 `/` 与空段，解码后的段不得为 `.` 或 `..`。
- 规范串各段先解码再编码：只保留 RFC 3986 非保留字符与 `:`，其余按 UTF-8 写成大写 `%XX`；qualifier 按键升序。

## 输出

- 报告含 `file`、`name`、`valid`、`error`、`items`、`groups`；文件无效时 `error` 非空，后两项为 `null`。
- `items` 与输入一一对应，项为 `{index, input, ok, error, purl, type, namespace, name, version, qualifiers, subpath}`；`purl` 为规范串。
- `namespace`、`version`、`subpath` 为解码后的字符串，缺省为 `null`；`qualifiers` 为解码后的对象，无项时为 `{}`。
- 解析失败时 `ok` 为 `false`，`error` 为错误码，`purl` 及其后各字段为 `null`。
- 错误码：`INVALID_SCHEME`、`INVALID_TYPE`、`INVALID_ENCODING`、`MISSING_NAME`、`MISSING_NAMESPACE`、`UNEXPECTED_NAMESPACE`、`INVALID_QUALIFIER`、`DUPLICATE_QUALIFIER`、`INVALID_SUBPATH`。
- `groups` 把规范串相同的合法项归为一组，项为 `{purl, indexes}`，按 `purl` 码点升序，`indexes` 升序，单项也成组。
