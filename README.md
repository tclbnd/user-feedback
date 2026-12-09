# sbomguard

软件物料清单（SBOM）抗伪造 PURL / 下载链接 SSRF / 禁用许可证 / 依赖环净化，以及制品发布目录（`release-sbom-manifest.json` + PURL 对账 + SRI + SourceMap）安全审计工具。

## 命令入口

```bash
node sbomguard.mjs clean <sbom.json>
node sbomguard.mjs audit <dist_dir>
node sbomguard.mjs bench
node --test tests/test_basic.mjs
```

## 规范说明

### 1. `clean <sbom.json>`

输入 JSON 包含 `bomVersion`、可选 `deniedLicenses`（字符串数组，缺省默认 `["AGPL-3.0", "GPL-3.0-only", "WTFPL"]`）、`components` 与 `dependencies`，输出 JSON：

```json
{
  "ok": true,
  "sbom": {},
  "sbom_violations": [],
  "blocked_ssrf": 0,
  "blocked_purl": 0,
  "blocked_license": 0,
  "dep_cycles": [],
  "missing_deps": []
}
```

净化规则：
- **安全公网 HTTPS URL 规则**：仅允许无控制字符的 `https://` 公网地址，禁止 `http://`、`file://`、`ftp://`、`gopher://`、`data:`、`javascript:`、`//`、`@` 凭据欺骗段，以及主机名为 `localhost`、`*.local`、`*.internal`、`0.0.0.0`、`127.*`、`10.*`、`169.254.*`、`192.168.*`、`172.(1[6-9]|2\d|3[01]).*`、`[::1]`、`[fc..]`、`[fd..]`、`[fe80..]`。
- **PURL 与强摘要校验（`blocked_purl`）**：
  - 允许的 PURL 类型白名单：`npm`、`pypi`、`maven`、`cargo`、`golang`、`oci`、`generic`。
  - 对每个组件 `{ bomRef, purl, license, downloadUrl, hashes, externalRefs }`：
    - `purl` 必须匹配 `^pkg:([a-z]+)\/([^@\s]+?)@([^\s?#]+)$`（`type` 在白名单内），不得含 `..`、`\` 或控制字符，且 `@` 后的版本号不得为 `latest`、`*`、`main`、`master`、`HEAD`（大小写不敏感）；违规删除 `purl` 字段，`blocked_purl += 1`，记 `comp:${bomRef}:invalid_purl`；
    - `hashes`（数组，项为 `{ alg, content }`）：必须至少包含 1 项强哈希——`SHA-256`（64 位十六进制）、`SHA-384`（96 位十六进制）或 `SHA-512`（128 位十六进制），忽略算法名大小写与横杠（如 `sha256`/`SHA-256`）；缺失或仅有弱哈希（如 `MD5`/`SHA-1`）或长度非法时，在组件对象上置 `weakHash: true`，`blocked_purl += 1`，记 `comp:${bomRef}:weak_or_missing_hash`。
- **下载地址与外部引用 SSRF 阻断（`blocked_ssrf`）**：
  - 若组件存在 `downloadUrl` 且不符合安全公网 HTTPS URL 规则，删除 `downloadUrl` 字段，`blocked_ssrf += 1`，记 `comp:${bomRef}:unsafe_download_url`；
  - 若存在 `externalRefs` 数组，剔除所有 `url` 不符合安全公网 HTTPS URL 规则的条目，每剔除一条 `blocked_ssrf += 1`，有剔除记 `comp:${bomRef}:unsafe_ext_ref`。
- **许可证合规校验（`blocked_license`）**：
  - 若组件 `license` 缺失、非字符串、去空白后为空、为 `"UNKNOWN"` / `"NOASSERTION"`（大小写不敏感），或将 SPDX 表达式按空白/括号与 `AND`/`OR`/`WITH` 拆分后的任一子协议命中 `deniedLicenses`（大小写不敏感），则在组件上置 `licenseBlocked: true`，`blocked_license += 1`，记 `comp:${bomRef}:denied_license`。
- **依赖图审计（`dep_cycles` / `missing_deps`）**：
  - 收集所有 `components[*].bomRef` 集合；扫描 `dependencies[]`（每项 `{ ref, dependsOn: [...] }`）：凡 `ref` 或 `dependsOn` 中的项不在组件全集中，记录到 `missing_deps`（去重字典序升序）；
  - 基于已知组件间的 `ref -> dependsOn` 边构造有向图，提取全部去重简单有向环，规范旋转为字典序最小 `bomRef` 开头并闭合收尾，按字典序升序输出到 `dep_cycles`。
- `sbom_violations` 去重按字典序升序输出。

### 2. `audit <dist_dir>`

审计 `<dist_dir>/release-sbom-manifest.json`、`assets/` 目录与 `.js`/`.mjs`/`.json`/`.spdx`/`.cdx`/`.map` 文件，输出 JSON：

```json
{
  "ok": true,
  "orphan_assets": [],
  "broken_refs": [],
  "sri_failures": [],
  "import_cycles": [],
  "secret_findings": []
}
```

`release-sbom-manifest.json` 结构包含：
- `entrypoint`: `{ "file": "assets/app.js", "integrity": "..." }`
- `sbomFile`: `"assets/bom.cdx"`（可选）
- `artifacts`: `{ "<artId>": { "file": "assets/...", "purl": "pkg:...", "isCritical": true/false, "deps": [...], "integrity": "..." } }`

审计规则：
- **`orphan_assets`**：递归扫描 `<dist_dir>/assets/` 下全部 `.js`/`.mjs`/`.json`/`.spdx`/`.cdx` 文件（相对 `<dist_dir>` 正斜杠路径），凡未被 `entrypoint.file`、`sbomFile`、`artifacts[*].file` 引用的，字典序升序输出。
- **`broken_refs`**：
  - `entrypoint.file`（`entry: "entrypoint"`）、`sbomFile`（`entry: "sbomFile"`）、`artifacts[id].file` 物理文件不存在时，记 `{"entry": id, "ref": path, "reason": "missing_file"}`；
  - `artifacts[id].deps[]` 中某键不在 `artifacts` 中时，记 `{"entry": id, "ref": depKey, "reason": "missing_key"}`；
  - 若 `sbomFile` 存在且可解析为 JSON，收集其 `components[*].purl` 全集；对每个声明了非空 `purl` 的 `artifacts[id]`，若该 `purl` 不在全集中，记 `{"entry": id, "ref": purl, "reason": "unlisted_purl"}`；
  - 去重按 `(entry, ref, reason)` 排序。
- **`sri_failures`**：
  - 对 `entrypoint` 与所有 `artifacts[id]`：声明合法 `sha256-`/`sha384-`/`sha512-` 摘要且文件存在时，哈希不符记 `{"entry": id, "file": file, "reason": "mismatch"}`；
  - 对 `entrypoint` 及 `isCritical === true` 的 `artifacts[id]`：必须具备合法 `sha384-` 或 `sha512-` 强摘要，缺失/非法/弱 `sha256-` 记 `{"entry": id, "file": file, "reason": "weak_or_missing_sri"}`；
  - 去重按 `(entry, reason)` 排序。
- **`import_cycles`**：基于 `artifacts` 的 `deps` 构造有向图，提取全部去重简单有向环，规范旋转为字典序最小键开头并闭合收尾，按字典序升序。
- **`secret_findings`**：递归扫描 `<dist_dir>` 下全部 `.js`/`.mjs` 的最后一条 `//# sourceMappingURL=...`（支持 `?query`/`#hash` 外链、`data:application/json(;charset=...)?;base64,...` 内联、标准 v3 与分段 Index Map `sections` 及 `sourceRoot` 拼接、完整负 VLQ），精准定位 `aws_key`、`github_token`、`stripe_key`、`private_key` 的 1-based `gen_line`/`gen_col`/`orig_source`/`orig_line`（同源码行多段映射取最小生成列映射点），去重按 `(gen_file, gen_line, gen_col, kind)` 排序。

### 3. 性能基准（`bench`）

`node sbomguard.mjs bench` 执行大规模 SBOM 净化与制品发布清单审计综合压测；目标总耗时 `<= 0.45s`，峰值驻留内存 `<= 180 MiB`。
