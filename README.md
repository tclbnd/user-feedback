# tplguard — LLM Prompt 模板安全沙箱与污点防注入渲染引擎

## 运行入口

```bash
python3 -B tplguard_check.py fixtures/basic_tplguard.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`tplguard` 包需导出：
- `TemplateError(ValueError)`：模板语法错误、未闭合标签、未定义变量、私有属性访问、超限迭代或 Schema 违规时抛出。
- `render_template(template, context, untrusted_vars=None, escape_mode="xml", max_iterations=200)`：编译并在安全沙箱中渲染模板字符串，返回渲染结果字符串。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 模板语法与沙箱规范

### 1. 标签与空白控制
- 插值 `{{ expr }}`、语句 `{% stmt %}`、注释 `{# comment #}`（注释不输出）、原样块 `{% raw %}...{% endraw %}`（块内所有内容原样输出，不解析 `{{`/`{%`/`{#`）。
- 空白控制符：标签起始 `{{-` / `{%-` / `{#-` 剥离紧邻前导文本段末尾的所有空白（`rstrip()`）；标签结尾 `-}}` / `-%}` / `-#}` 剥离紧邻后续文本段开头的所有空白（`lstrip()`）。

### 2. 控制流与表达式
- `{% if cond %} ... {% elif cond %} ... {% else %} ... {% endif %}`（支持任意层嵌套）。
- `{% for var in expr %} ... {% else %} ... {% endfor %}`：迭代对象须为列表；循环体内自动绑定 `var` 与只读 `loop` 对象（`loop.index` 从 1 起、`loop.index0` 从 0 起、`loop.first`、`loop.last`、`loop.length`）；列表为空时执行 `{% else %}` 分支（若有）；单次渲染全模板累计循环步数超过 `max_iterations`（正严格整数）抛 `TemplateError`。
- 表达式支持：
  - 字面量：字符串（`'...'`/`"..."`，支持 `\'`/`\"`/`\\`/`\n`/`\t`）、整数、浮点、`true`/`false`/`null`；
  - 变量路径：`name`、`a.b`、`a[0]`、`a["k"]`（**安全沙箱禁令**：任意以 `_` 开头的属性名或键访问均抛 `TemplateError`；变量或键不存在时抛 `TemplateError`，仅在顶层紧接 `| default(fallback)` 过滤器时允许将未定义变量回退为 `fallback`）；
  - 运算符（优先级从低到高）：`or` < `and` < `not` < 比较（`==`, `!=`, `<`, `<=`, `>`, `>=`, `in`, `not in`），支持 `(...)` 分组；比较时 `bool` 不等于 `int`（`true != 1`）；
  - 管道过滤器（左结合）：
    - `trim`：去首尾空白；`lower` / `upper`：大小写转换；
    - `default(val)`：当输入未定义、为 `null` 或空串 `""` 时替换为 `val`；
    - `join(sep)`：将列表元素转字符串后用 `sep` 拼接；
    - `truncate(n)`：若字符串长度 `> n`（非负整数），截断为前 `n` 字符并追加 `"..."`；
    - `escape_xml`：执行 XML 转义（`& -> &amp;`, `< -> &lt;`, `> -> &gt;`, `" -> &quot;`, `' -> &#x27;`）并标记为已安全转义；
    - `escape_json`：用 `json.dumps(str(v), ensure_ascii=False)` 编码并标记为已安全转义；
    - `safe`：显式解除污点标记，禁止后续自动转义。

### 3. 污点传播与防注入自动转义
- `untrusted_vars`（可选字符串列表，默认 `[]`）：列出的顶层上下文变量名初始带有 `tainted = True`；其任意子属性、下标元素、经 `for` 迭代出的循环变量以及经 `trim`/`lower`/`upper`/`join`/`truncate`/`default` 处理（若使用了污点值）后的结果均继承 `tainted = True`。
- 在 `{{ expr }}` 渲染输出字符串时，若求值结果仍为 `tainted` 且未经 `safe`/`escape_xml`/`escape_json` 解除，则按 `escape_mode` 自动执行**单次**转义：
  - `"xml"`：同 `escape_xml`；
  - `"markdown_fence"`：统计内容中连续反引号 `` ` `` 的最大长度 `k`，取 `m = max(3, k + 1)` 个反引号包裹为 `` "`"*m + "\n" + text + "\n" + "`"*m ``；
  - `"none"`：不自动转义。
- `bool` 插值渲染为 `"true"`/`"false"`，`null` 渲染为 `""`，数字与字符串按常规文本渲染。

### 4. 用例格式
顶层含非空字符串 `name` 与非空列表 `operations`，支持 `{"op": "render", "template": str, "context": dict, "untrusted_vars": [...] (可选), "escape_mode": "xml"|"markdown_fence"|"none" (可选), "max_iterations": int (可选)}` -> `{"op": "render", "output": str}`。
