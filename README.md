# cssmatch — 现代 CSS 选择器层叠求值与增量样式失效引擎

零第三方依赖的 Node.js (ESM) 样式引擎，支持 Selectors Level 4 复合与嵌套逻辑伪类选择器、CSS Cascade Level 5 `@layer` 与 `!important` 层序反转以及基于失效集的 DOM 局部变更精准增量重算。

## 运行与测试

```sh
node bin/cssmatch.mjs run <case.json>
node bin/cssmatch.mjs bench
node --test tests/test_basic.mjs
```

## 输入协议 (`case.json`)

```json
{
  "css": "@layer base, theme; @layer base { .card { color: black !important; } } ...",
  "dom": { "id": "root", "tag": "div", "domId": "app", "classes": ["shell"], "attrs": {"data-env": "prod"}, "children": [] },
  "mutations": [
    { "op": "addClass", "target": "n1", "value": "active" },
    { "op": "removeClass", "target": "n1", "value": "active" },
    { "op": "setAttr", "target": "n1", "name": "data-state", "value": "open" },
    { "op": "removeAttr", "target": "n1", "name": "data-state" },
    { "op": "setId", "target": "n1", "value": "hero" },
    { "op": "appendChild", "parent": "n1", "node": { "id": "n9", "tag": "span", "classes": ["badge"], "attrs": {}, "children": [] } },
    { "op": "removeNode", "target": "n9" }
  ],
  "queries": ["root", "n1"]
}
```

非法 JSON、未知变更类型、引用不存在节点或语法损坏的 CSS 选择器须向 stdout 输出 `{"error":"INVALID"}` 并以退出码 `1` 退出。

## 选择器与层叠语义

1. **基础与组合符**：支持通配 `*`、标签名、类 `.cls`、ID `#id`、属性 `[k]` / `[k=v]` / `[k~=v]` / `[k^=v]` / `[k$=v]` / `[k*=v]`，以及后代 ` `、子代 `>`、相邻兄弟 `+`、后续兄弟 `~`。
2. **嵌套逻辑与关系伪类**：
   - `:where(S1, S2, ...)` 恒计特异性 `(0, 0, 0)`；
   - `:is(S1, S2, ...)`、`:not(S1, S2, ...)` 与 `:has(R1, R2, ...)` 均按参数列表最高三元组 `(id, class_attr_pseudo, type)` 计特异性；`:has()` 支持相对后代及显式 `>`、`+`、`~` 起始组合符。
3. **`@layer` 与 `!important` 层叠顺序**（从低到高）：
   - 普通声明：`@layer` 按首次声明顺序升序 < 无层普通声明；
   - `!important` 声明：无层 `!important` < `@layer !important` 按声明顺序**逆序**（越早声明的层越强！）；
   - 同层同重要性内按特异性字典序比较，再按源码顺序后胜先。

## 输出与性能门槛

`run` 输出单行 JSON：`{"initial_styles":{...},"final_styles":{...},"final_digest":"<16-hex>","mutation_steps":[{"recomputed":N,"total_nodes":M,"digest":"<16-hex>"},...],"avg_recompute_ratio":R}`。

`bench` 构造 3,000 节点深层 DOM 树、400 条复杂规则与 300 次局部变更，验证每步增量样式与全量重算 100% 逐属性一致，满足 `ok == true`、`avg_recompute_ratio < 0.08`、`seconds <= 0.60` 且峰值 RSS `<= 96 MiB`。
