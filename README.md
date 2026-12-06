# ldapdn — RFC 4514 LDAP 专有名称（DN）严格解析、规范化与子树比对引擎

纯 Python 3.9+ 标准库实现，遵循 RFC 4514（String Representation of Distinguished Names）、RFC 4512 §1.4（descr / numericoid）与 RFC 4517 §4.2.11（caseIgnoreMatch）。

## 运行入口

```bash
python3 -B ldapdn_check.py fixtures/basic_dn.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无参数打印用法并返回退出码 `2`；全部文件 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。
- stdout 输出 JSON 数组，每个文件对应 `{"file": "<文件名>", "name": "<用例名>", "valid": bool, "results": [...]|null, "error": null|"<错误信息>"}`。

## 模块导出

`ldapdn` 包导出：
- `LdapDnError(ValueError)`：DN 语法、转义、UTF-8 或操作 Schema 不合法时抛出。
- `parse_dn(dn_str)`：返回 RDN 列表（从最具体到最通用），`""` 为 Root DSE，解析为 `[]`。
- `canonicalize_dn(dn_str)`：输出 RFC 4514 规范化字符串。
- `dn_equals(left, right)`：按 RFC 4514 / RFC 4517 语义判断两个 DN 是否等价。
- `is_ancestor(ancestor, target, strict=False)`：判断 `ancestor` 是否为 `target` 的祖先子树（`strict=True` 时不含自身）。
- `evaluate_case(payload)`：校验用例并依次执行全部 `operations`。

## 规范要点

- 语法严格按 RFC 4514 §3，过时的 `;` 分隔符与 RFC 4514 不允许的写法一律抛 `LdapDnError`；同一 RDN 内不得出现重复的规范化属性类型。
- 规范属性类型：命中下列 OID 时转为对应小写短名，否则 `descr` 转小写、`numericoid` 原样保留：`2.5.4.3`→`cn`，`2.5.4.5`→`serialnumber`，`2.5.4.6`→`c`，`2.5.4.7`→`l`，`2.5.4.8`→`st`，`2.5.4.9`→`street`，`2.5.4.10`→`o`，`2.5.4.11`→`ou`，`0.9.2342.19200300.100.1.1`→`uid`，`0.9.2342.19200300.100.1.25`→`dc`。
- AVA 字典：`{"type": 规范类型, "raw_type": 原始类型, "value": str, "is_hex": bool}`；`#hexstring` 值表示为 `"#" + 小写十六进制`，常规值为转义解码后的字符串（`\HH` 字节序列按严格 UTF-8 解码）。
- 每个 RDN 内 AVA 按 `(type, is_hex, value)` 升序排列；`canonicalize_dn` 以 `+` 连接 AVA、以 `,` 连接 RDN，常规值保留原始大小写与空白，按 RFC 4514 §2.4 最小转义输出（控制字符用小写 `\hh`），`#hex` 值原样输出。
- 等价比较：常规值按 RFC 4517 caseIgnoreMatch（空格规整后 Unicode `casefold()`）比较；`#hex` 值只与 `#hex` 值按小写十六进制串精确比较。

## 用例 Schema 与输出

顶层须含非空字符串 `name` 与非空列表 `operations`，字符串字段必须为 `str`，`strict` 必须为严格 `bool`：
- `{"op": "parse", "dn": str}` -> `{"op": "parse", "rdns": [...], "canonical": str}`
- `{"op": "canonicalize", "dn": str}` -> `{"op": "canonicalize", "canonical": str}`
- `{"op": "equals", "left": str, "right": str}` -> `{"op": "equals", "equal": bool}`
- `{"op": "is_ancestor", "ancestor": str, "target": str, "strict": bool}`（`strict` 可选，默认 `false`）-> `{"op": "is_ancestor", "is_ancestor": bool}`
