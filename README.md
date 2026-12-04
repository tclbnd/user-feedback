# piiguard — AI 护栏 PII 检测与可逆脱敏 Vault 引擎

纯 Python 3.9+ 标准库实现的 LLM 输入/输出个人敏感信息（PII）识别、重叠跨度仲裁与可逆脱敏还原引擎。

## CLI 契约

```bash
python3 -B piiguard_check.py <input1.json> [input2.json ...]
```

- 无参数时以退出码 `2` 退出；每份输入 JSON 对应输出列表中的一个报告对象。
- 报告格式：`{"name": str, "valid": bool, "error": str|None, "results": [...]}`。
- 输入不满足 Schema、JSON 非法或文件不可读时，该报告 `valid: false`，CLI 整体退出码为 `1`；全部合法则退出码为 `0`。

## 输入 Schema

```json
{
  "name": "case_id",
  "operations": [
    {"op": "detect", "text": "...", "types": ["CN_ID", "BANK_CARD"]},
    {"op": "redact", "text": "...", "mode": "token", "types": null},
    {"op": "restore", "text": "...", "vault": {"<<PII:CN_PHONE:1>>": "13812345678"}}
  ]
}
```

- `name` 为非空字符串，`operations` 为非空列表。
- `op` 取值为 `"detect"`、`"redact"` 或 `"restore"`；`text` 必填字符串。
- `types` 可选（`null` 或非空类型名列表，合法集合：`CN_ID`、`BANK_CARD`、`EMAIL`、`CN_PHONE`、`IPV4`）；`mode` 可选（默认 `"token"`，支持 `"token"` / `"mask"`）；`restore` 时 `vault` 必填为 `dict[str, str]`。

## 实体识别与校验规范

所有实体须满足外部边界隔离（不得从更长数字/字母标识中截断，如 20 位编号内部的子串或 `1.2.3.4.5` / `v1.2.3.4`）：
- `CN_ID`：GB 11643-1999 18 位身份证号，校验省级行政区码（有效国标前两位）、真实公历出生日期（含闰年规则，年份 `1900..2099`）与 ISO 7064 MOD 11-2 校验码（末位 `X`/`x` 均合法）。
- `BANK_CARD`：13–19 位纯数字或以空格/`-` 分组的卡号（起止必为数字，无连续分隔符），须通过 ISO/IEC 7812 Luhn 校验。
- `CN_PHONE`：中国大陆 11 位手机号（`1[3-9]\d{9}`），支持可选 `+86`/`86` 前缀与空格/`-` 分隔。
- `EMAIL`：标准邮箱（本地段无首尾 `.` 与连续 `..`，域名至少两段、标签 `1..63` 字符且首尾非 `-`，TLD 至少 2 位字母）。
- `IPV4`：标准点分十进制四段 `0..255`，禁止前导零（如 `01` 非法，单 `0` 合法），前后不得紧贴字母、数字或 `.`。

## 重叠仲裁规则

当候选跨度 `[start, end)` 重叠时，按以下全局优先级择优保留无重叠子集：
1. 跨度长度 `end - start` 更长者优先；
2. 起始位置 `start` 更小者优先；
3. 类型优先级：`CN_ID > BANK_CARD > EMAIL > CN_PHONE > IPV4`。

输出 `entities` 按 `start` 升序排列，每项为 `{"type": str, "value": str, "start": int, "end": int}`。

## 脱敏与还原规范

- `token` 模式：占位符格式为 `<<PII:{TYPE}:{INDEX}>>`，同一 `(type, value)` 复用同一占位符；各类型编号从 `1` 递增，且必须跳过原文中已经字面出现的同类占位符编号以避免还原碰撞。
- `mask` 模式：`CN_ID` 保留前 3 后 4 位、中段以 `*` 填满；`BANK_CARD` 仅掩码数字，保留前 4 后 4 位数字并保持原分隔符；`CN_PHONE` 仅掩码 11 位主体号码的中间 4 位（保留前缀与分隔符）；`EMAIL` 本地段保留首字符加 `***` 接 `@domain`；`IPV4` 保留前两段为 `a.b.*.*`；`vault` 返回 `{}`。
- `restore` 操作：单遍扫描还原 `text` 中存在于 `vault` 的占位符，禁止对替换后的值再次展开，未在 `vault` 中登记的占位符保持原样。
- 返回格式：
  - `detect`：`{"op": "detect", "count": int, "entities": [...]}`
  - `redact`：`{"op": "redact", "text": str, "vault": dict, "entities": [...]}`
  - `restore`：`{"op": "restore", "text": str, "restored_count": int}`
