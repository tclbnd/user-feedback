# iso8583pay

`iso8583pay` 是基于 Python 3.9 标准库的 **ISO 8583:1987** 金融支付二进制报文解包与风控校验网关（ASCII/BCD 混合编码）。

## 目录结构
`payparse.py`（CLI 入口）、`iso8583pay/__init__.py`、`iso8583pay/parser.py`、`fixtures/`、`tests/test_iso8583pay.py`。

## 协议与域类型契约
- **报文头**：2 字节压缩 BCD MTI（4 位数字，首位为 `0`），后接 8 字节二进制主位图（MSB-first 对应 DE 1–64）；Bit 1 置位时紧接 8 字节次位图（DE 65–128，不可全 0 且 Bit 65 须为 0）。报文末不得有多余尾字节。
- **编码与变长**：压缩 BCD 每半字节限 `0..9`；奇长 `BCD_R` 右对齐左补 `0`，奇长 `BCD_L`/`TRACK2` 左对齐右补 `0`（填充半字节须为 `0`）；`TRACK2` 另许 `0xD` 解码为 `'='`。`LLVAR` 为 1B BCD 长度（00–99），`LLLVAR` 为 2B BCD 长度（000–999，首半字节须为 `0`）。`ASCII` 限 `0x20..0x7E`；`TLV` 按 EMV/ISO 7816-4 BER-TLV 解析。
- **支持域**：
  - 定长：`3`(6 `BCD_R`), `4`(12 `BCD_R`), `7`(10 `BCD_R` `MMDDhhmmss`), `11`(6 `BCD_R`), `12`(6 `BCD_R` `hhmmss`), `13`(4 `BCD_R` `MMDD`), `22`(3 `BCD_R`), `25`(2 `BCD_R`), `37`(12 `ASCII`), `38`(6 `ASCII`), `39`(2 `ASCII`), `41`(8 `ASCII`), `42`(15 `ASCII`), `49`(3 `ASCII`), `64`(8 `BIN`), `70`(3 `BCD_R`), `90`(42 `ASCII`), `128`(8 `BIN`)。
  - 变长：`2`(`LLVAR`≤19 `BCD_L`), `32`(`LLVAR`≤11 `BCD_L`), `35`(`LLVAR`≤37 `TRACK2`), `48`/`55`(`LLLVAR`≤999 `TLV`), `102`(`LLVAR`≤28 `ASCII`)。
- **MAC**：无次位图限用 DE64，有次位图限用 DE128；提供 `mac_key_hex` 时须含对应 MAC 且满足 `HMAC-SHA256(key, raw[:-8])[:8] == raw[-8:]`。

## 输入、CLI 与输出契约
```bash
python3 -B payparse.py fixtures/basic_sale.json [more.json ...]
```
输入 JSON：`{"name"?: "...", "hex": "<报文十六进制>", "mac_key_hex"?: "<密钥十六进制>"}`。
按参数顺序输出 JSON 数组并退出码 `0`（缺参数退出 `2`）：
```json
{
  "name": "basic_sale",
  "valid": true,
  "error": null,
  "mti": "0210",
  "has_secondary_bitmap": false,
  "bitmap_fields": [37, 38, 39, 41, 42, 49],
  "fields": { "37": "202612020001", "39": "00", "49": "156" },
  "tlv": {},
  "mac_verified": null,
  "risk": { "amount_minor": null, "pan_luhn_ok": null }
}
```
- `fields` 键为十进制域号字符串（`BIN`/`TLV` 存原始小写 hex）；存在 DE48/55 时 `tlv[de]` 存有序 `[[TAG_UPPER, VAL_LOWER], ...]`。
- `risk.amount_minor` 取 `int(DE4)`，`risk.pan_luhn_ok` 为 DE2 Luhn 校验结果（缺失则为 `null`）。
- 任意解包、日历时间或 MAC 失败时返回 `valid: false`、非空 `error`，其余容器置空/`null`。
