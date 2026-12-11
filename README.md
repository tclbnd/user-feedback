# cssspec — 零依赖现代 CSS 级联层、函数式伪类特异性与自定义属性计算引擎

## 概览

`cssspec` 是纯 Node.js ESM 实现的零外部依赖 CSS Cascade Level 5 与 Selectors Level 4 样式解析计算引擎，完整支持组合选择器匹配、`:is()`/`:where()`/`:not()` 特异性计算、`@layer` 级联层序与 `!important` 反转优先级、自定义属性 `var()` 嵌套回退与环路检测、IACVT 失效回退以及属性继承与全局关键字求值。

## 运行与测试

```bash
node bin/cssspec.mjs compute <doc.json>
node bin/cssspec.mjs bench
node --test tests/test_basic.mjs
```

## 输入文档协议（`<doc.json>`）

输入为 JSON 对象：
- `layerOrder`（可选字符串数组）：预声明的具名级联层顺序（从低到高），后续规则中首次出现的新具名层按出现顺序追加至末尾；
- `rules`（必填数组）：每条规则 `{"layer":null|"name","selector":"...","decls":[{"prop":"color","value":"red","important":false},...]}`；
- `tree`（必填对象）：根节点及子树，每个节点 `{"tag":"div","id":"app","classes":["a","b"],"attrs":{"data-role":"nav"},"inline":[{"prop":"...","value":"...","important":false}],"children":[...]}`（`id` 可选，无 `id` 的节点以遍历路径索引，带 `id` 的节点按 `id` 纳入输出 `computed` 映射）。

### 1. 选择器语法与特异性 `[a, b, c]`
- 支持逗号分隔选择器列表、后代（空格）、子代（`>`）、相邻兄弟（`+`）、通用兄弟（`~`）组合子；
- 复合选择器支持标签名、通配符 `*`、`#id`、`.class`、属性选择器（`[k]`、`[k=v]`、`[k^=v]`、`[k$=v]`、`[k*=v]`）、`:first-child`、`:last-child`、`:empty` 以及函数式伪类 `:is(...)`、`:where(...)`、`:not(...)`；
- 特异性规则：
  - `#id` 计 `(1,0,0)`；`.class` / 属性选择器 / 常规伪类计 `(0,1,0)`；标签名计 `(0,0,1)`；`*` 计 `(0,0,0)`；
  - `:where(...)` 内部无论多复杂特异性恒为 `(0,0,0)`；
  - `:is(...)` 与 `:not(...)` 取参数选择器列表中特异性最高的一项（不累加多项）；
  - 同一规则的选择器列表中若多项匹配同一节点，取匹配项中特异性最高者。

### 2. `@layer` 级联层序与 `!important` 反转
- 非强制声明（`important: false`）：内联普通样式 > 未分层普通样式 > 具名层按层序号由大到小；同层再比特异性与声明先后顺序；
- 强制声明（`important: true`）：全部强制声明高于所有普通声明；其中内联强制样式 > 具名层按层序号**由小到大**（最先声明的低层 `!important` 优先级最高） > 未分层强制样式；同层再比特异性与声明先后顺序。

### 3. 自定义属性 `var()` 求值、环检测与 IACVT 回退
- 以 `--` 开头的自定义属性默认继承自父节点；
- 支持任意多层嵌套回退（如 `var(--a, var(--b, 12px))`）及单值内多个 `var()` 展开；
- 若自定义属性存在直接或间接引用环（`--a -> --b -> --a`），环上所有变量变为无效（guaranteed-invalid），绝不崩溃或死循环；
- 若引用的变量未定义或无效且无回退，触发计算值阶段失效（IACVT）：标准可继承属性回退至父节点计算值（根节点取初始值），不可继承属性回退至初始值；自定义属性标记为无效。

### 4. 标准属性表与全局关键字
- 可继承属性及初始值：`color:"black"`、`font-size:"16px"`、`line-height:"1.5"`、`font-weight:"400"`、`text-align:"left"`、`visibility:"visible"`；
- 不可继承属性及初始值：`background:"transparent"`、`display:"block"`、`margin:"0px"`、`padding:"0px"`、`border:"none"`、`opacity:"1"`、`z-index:"auto"`；
- 全局关键字：`initial` 取初始值，`inherit` 取父节点计算值（根节点取初始值），`unset` 对可继承属性等价 `inherit`、对不可继承属性等价 `initial`。

## 输出格式与错误处理

1. `node bin/cssspec.mjs compute <doc.json>` 成功退出码 `0` 输出单行 JSON：
   `{"op":"compute","ok":true,"node_count":N,"rule_count":R,"cycles_detected":CY,"computed":{"<id>":{"color":"...",...},...},"checksum":"<16hex>"}`
2. `node bin/cssspec.mjs bench` 成功退出码 `0` 输出单行 JSON：
   `{"ok":true,"nodes":2000,"rules":300,"invariants_ok":true,"checksum":"<16hex>","seconds":SEC,"peak_rss_bytes":RSS}`
   - 性能与质量目标：`ok == true`、`nodes == 2000`、`rules == 300`、`invariants_ok == true`、连续运行 `checksum` 一致、`seconds <= 0.45`、峰值 RSS `<= 128 MiB`。
3. 任何非法参数、缺失文件、非法 JSON、非法选择器语法或损坏文档结构：退出码 `1`，输出 `{"ok":false,"error":"INVALID"}`。
