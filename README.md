# cssflex — 零依赖多行嵌套弹性盒约束布局引擎

## 概览

`cssflex` 是纯 C++17 实现的零外部依赖 CSS Flexbox Level 1（多行嵌套弹性盒）确定性布局求解引擎。

## 构建与运行

```bash
make all
./cssflex layout <case.txt>
./cssflex bench
make test
make asan
```

> 若运行环境的系统 `TMPDIR` 不可写，可用 `./build.sh <target>` 代替 `make <target>`：
> 它会把编译器临时目录指向仓库内的 `.tmp/`，并可执行 `./build.sh test` / `./build.sh asan`。
```

## 命令行协议

### 1. `./cssflex layout <case.txt>`

读取纯文本布局脚本，求解整棵弹性盒树的最终边框盒（`border-box`）几何坐标与基线，向 `stdout` 输出单行 JSON（退出码 `0`）：

```json
{
  "ok": true,
  "node_count": 3,
  "checksum": "a1b2c3d4e5f60718",
  "nodes": [
    {"id": "root", "x": 0.0000, "y": 0.0000, "w": 600.0000, "h": 120.0000, "baseline": 120.0000}
  ]
}
```

- `nodes` 数组按节点 `id` 字典序升序排列；
- `x, y` 为节点边框盒左上角相对视口原点 `(0, 0)` 的全局坐标；
- `w, h` 为节点最终边框盒宽度与高度；
- `baseline` 为节点基线相对自身边框盒顶边的垂直偏移；
- 若脚本不存在、语法非法、节点 ID 重复、缺失唯一根节点、引用未知父节点、出现负的宽高/内边距/边框/缝隙/伸缩因子/上下限或非法枚举值，退出码为 `1` 并向 `stdout` 输出 `{"ok":false,"error":"INVALID"}`。

### 2. `./cssflex bench`

在内存中构建包含至少 `12000` 个节点的多层嵌套复杂弹性盒树（覆盖 4 种 `dir`、多行 `wrap`/`wrap-reverse`、`order` 重排、级联 `min/max` 约束冻结、`margin:auto` 吸纳、`stretch` 嵌套二次重排、`baseline` 对齐与 `rgap`/`cgap`），分别在 `1280x900` 与 `640x900` 两个视口断点下执行完整回流并校验全部几何不变量，向 `stdout` 输出单行 JSON（退出码 `0`）：

```json
{"ok":true,"nodes":12001,"passes":2,"checksum":"...","seconds":0.045120,"peak_rss_bytes":16777216}
```

验收指标：
- `ok == true`，`nodes >= 12000`，`passes == 2`；
- 连续运行确定性一致，`seconds <= 0.40`，进程峰值 RSS `<= 48 MiB`。

## 脚本语法

空行及以 `#` 开头的行被忽略。支持两类指令：

1. `VIEWPORT <w> <h>`：设置视口宽高（非负有限浮点数，默认 `800 600`；必须在任何 `NODE` 之前最多声明一次或显式设置）。
2. `NODE <id> <parent_id> [key=val ...]`：声明一个节点。`<parent_id>` 为 `-` 表示唯一根节点（必须存在且唯一，父节点须先于子节点声明）。

支持的属性（全部为 `border-box` 盒模型语义）：

| 属性 | 取值 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `dir` | `row` / `row-reverse` / `column` / `column-reverse` | `row` | 主轴方向 |
| `wrap` | `nowrap` / `wrap` / `wrap-reverse` | `nowrap` | 是否换行及交叉轴堆叠方向 |
| `jc` | `flex-start` / `flex-end` / `center` / `space-between` / `space-around` / `space-evenly` | `flex-start` | 主轴对齐（`justify-content`） |
| `ai` | `stretch` / `flex-start` / `flex-end` / `center` / `baseline` | `stretch` | 容器默认交叉轴项对齐（`align-items`） |
| `ac` | `stretch` / `flex-start` / `flex-end` / `center` / `space-between` / `space-around` / `space-evenly` | `stretch` | 多行交叉轴分布（`align-content`） |
| `as` | `auto` / `stretch` / `flex-start` / `flex-end` / `center` / `baseline` | `auto` | 单项覆盖交叉轴对齐（`align-self`） |
| `order` | 32 位有符号整数 | `0` | 视觉排序键，相同 `order` 保持声明先后顺序 |
| `grow` | 非负浮点数 | `0` | `flex-grow` 扩张因子 |
| `shrink` | 非负浮点数 | `1` | `flex-shrink` 收缩因子（按 `shrink * flex_base_size` 加权） |
| `basis` | `auto` / 非负浮点数 | `auto` | `flex-basis`（边框盒主轴基准尺寸） |
| `w`, `h` | `auto` / 非负浮点数 | `auto` | 显式边框盒宽/高（根节点 `w=auto` 取视口宽） |
| `minw`, `maxw`, `minh`, `maxh` | 非负浮点数（`max*` 允许 `inf`） | `0` / `inf` | 边框盒最小/最大尺寸约束，冲突时 `min` 优先于 `max` |
| `pad` | `l,t,r,b`（非负） | `0,0,0,0` | 内边距 |
| `border` | `l,t,r,b`（非负） | `0,0,0,0` | 边框厚度 |
| `margin` | `l,t,r,b`（实数或 `auto`） | `0,0,0,0` | 外边距（允许负值与 `auto`） |
| `rgap`, `cgap` | 非负浮点数 | `0` | `row-gap`（垂直间距）与 `column-gap`（水平间距） |
| `cw`, `ch` | 非负浮点数 | `0` | 叶子节点固有内容宽/高 |
| `bl` | `auto` / 浮点数 | `auto` | 叶子基线相对自身边框盒顶边偏移（`auto` 时为自身边框盒高度） |

## 布局核心语义规范

1. **盒模型与上下限夹紧**：所有尺寸均按 `border-box` 计算，内部内容区尺寸 `inner_w = max(0, w - pad_l - pad_r - bor_l - bor_r)`、`inner_h = max(0, h - pad_t - pad_b - bor_t - bor_b)`。当 `min > max` 时，按 CSS 规范先夹至 `max` 再与 `min` 取较大值（即 `max(min, min(val, max))`，`min` 胜出）。
2. **主轴基准尺寸与换行**：
   - `flex-base-size` 依次取显式 `basis`、显式主轴尺寸（`w` 或 `h`）、内容最大主轴尺寸（叶子为 `cw/ch + pad + border`，子容器为其内容自然展开尺寸加自身 `pad + border`；当列方向无换行容器具有确定交叉轴宽度且子容器以 `stretch` 拉伸且左右外边距均非 `auto` 时，按拉伸后的确定宽度对其内部折行测量自然高度）；
   - 假设主轴尺寸 `hyp_main = clamp(base, min_main, max_main)`；
   - 按 `(order, dom_index)` 稳定排序子项；`nowrap` 全部归入单行；`wrap`/`wrap-reverse` 在可用主轴内宽确定时按 `hyp_main + fixed_margin_main` 加上主轴 `gap` 贪心折行（每行至少 1 项）。
3. **迭代冻结求解弹性长度（W3C CSS Flexbox §9.7）**：
   - 正剩余空间使用 `grow`，负剩余空间使用 `shrink`（按 `shrink * flex_base_size` 加权缩放）；
   - 不参与伸缩（因子为 0 或基准已越过对应方向假设上限/下限）的项目初始冻结；
   - 若某轮未冻结项的原始因子之和 `< 1.0`，剩余空间按 `initial_free_space * sum_factor` 截顶；
   - 每轮对未冻结项分配后执行 `min/max` 夹紧并汇总总违规量 `sum(clamped - target)`：总违规量为 0 冻结全部剩余项；为正仅冻结下限夹紧项；为负仅冻结上限夹紧项，直至全部冻结。
4. **交叉轴计算、基线对齐与 `stretch` 嵌套重排**：
   - 水平主轴行内所有采用 `baseline` 对齐的子项共享行基线 `max(margin_top + item.baseline)`，该基线组总跨轴高度为 `max_ascent + max(item.h - item.baseline + margin_bottom)`；嵌套容器在自身未指定显式 `bl` 时，其基线递归继承第一条水平行的共享基线（含容器顶边框与顶内边距），否则回退到自身高度；
   - 确定行跨轴高度后，对于 `align == stretch`、交叉轴尺寸为 `auto` 且双侧交叉轴 `margin` 均非 `auto` 的子项，将其拉伸至行跨轴尺寸扣除交叉轴外边距并按 `min/max` 夹紧；若子项为嵌套容器且尺寸变更，则用新尺寸重新布局其内部子树。
5. **对齐、反转与 `margin: auto`**：
   - 主轴存在 `auto` 外边距且有正剩余空间时，`auto` 外边距平分剩余空间并屏蔽 `justify-content`；否则按 `justify-content` 分配（溢出时 `space-between` 退化为 `flex-start`，`space-around`/`space-evenly` 退化为 `center`）；
   - 交叉轴存在 `auto` 外边距时优先由 `auto` 外边距吸纳行内剩余空间；
   - `row-reverse` / `column-reverse` 反转主轴起止方向；`wrap-reverse` 反转交叉轴行堆叠方向与交叉轴起止对齐方向。
