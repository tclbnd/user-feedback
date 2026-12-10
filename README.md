# eshake

多入口 ES 模块图的静态无用代码消除与分块分析。需要 Node.js 20+，无第三方依赖。工具只读取给定目录下的源文本，不执行被分析的模块、不写任何文件、不发起网络请求。

```sh
node bin/eshake.mjs analyze examples/shop --entries app/cart.mjs,app/admin.mjs
node bin/eshake.mjs analyze examples/stars --entries hub.mjs
node bin/eshake.mjs bench
node --test tests/test_basic.mjs
```

`analyze` 输出一个 JSON 对象并以 0 退出；缺少工程目录或入口参数时以 2 退出。入口写成相对工程根的正斜杠路径，允许带 `./` 前缀，入口不存在时抛错。模块另外导出同步的 `analyze({ files, manifest, entries })` 与 `analyzeDirectory(root, entries)`，`files` 是路径到源文本的 Map。

## 工程与语法子集

工程根下递归收集扩展名为 `.mjs` 的文件（跳过点开头的名字与 `node_modules`），模块路径一律是相对工程根的正斜杠路径。依赖说明符只解析以 `./` 或 `../` 开头的相对形式并按导入方所在目录归一；其余说明符与指向工程外或缺失文件的相对说明符都记入 `externals`，不参与图遍历，经由它们的绑定既不保留也不消除。

需要识别的顶层形态：带副作用的裸导入；默认导入；具名导入含 `as` 改名；命名空间导入；`export` 修饰的 `const let var function class` 声明与 `export default`；`export { a, b as c }`；`export { x as y } from`；`export * from`；`export * as ns from`。行注释与块注释、单双引号字符串、模板字面量都要正确跳过，模板内插表达式里的标识符算真实引用。顶层语句以顶层分号或顶层块的收尾花括号为界，括号与字符串内部不切。

## 导出名解析

按 ECMA-262 的导出名解析与导出名收集规则实现，两者都要能在任意长度的 `export *` 环路上收敛，不得栈溢出或重复展开。

- 模块自身的具名导出与 `export * as` 优先于任何 `export *` 带入的同名绑定，被遮蔽的那一侧不再参与歧义判定。
- 某个名字只能经由多条 `export *` 取得，且这些路径指向的最终绑定不是同一个（模块路径与原始局部名都相同才算同一个）时，该名字判为歧义：它不作为任何一侧的绑定外传，两侧的原始符号都按未被引用处理，并在 `conflicts` 里记一条，归属模块是歧义出现的那一层。
- `default` 不随 `export *` 外传，只能靠自身声明或 `export { default as x } from` 取得。
- 名字在环路上回到起点仍未解析时按不存在处理。

## 保留与消除

入口模块导出的全部名字是保留起点，沿活跃声明体内的自由标识符逐层传递；属性名、对象字面量键名与关键字不算引用，三点展开里的标识符算对整体的引用。

命名空间对象只出现在静态属性访问里时，只保留被访问到的那些导出名；一旦出现下标访问、整体传参、展开或被 `export * as` 外传，就保留该模块导出名收集结果里的全部绑定。

顶层副作用由工程 `package.json` 的 `sideEffects` 决定：缺省或 `true` 视为全部模块可能有副作用；`false` 视为全部没有；字符串或字符串数组按相对工程根的路径通配匹配，`*` 不跨目录分隔，`**` 跨任意层级，不含分隔符的模式另外与文件名比较，`./` 前缀忽略。被判定有副作用的模块保留其顶层非声明语句，以及绑定已不活跃但初始化里含调用的声明（该声明只为执行效果保留，其绑定仍按已消除统计）；`/*#__PURE__*/` 标记的语句按可消除处理。被判定没有副作用的模块，顶层语句全部可消除。只做重导出的模块自身不留语句，但它的连边必须贯通。

## 分块

每个入口独占一块，被多个入口共同到达的模块合成一块以避免重复字节。块名为 `entry:<入口路径>` 或 `shared:<入口路径按字典序以加号连接>`，块列表按块名字典序。块内模块按确定性拓扑序排列：从入口按字典序出发，沿按目标路径排序的连边后序遍历，环上以首次进入的顺序定序，被依赖者在前。入口模块即使没有留下任何语句也保留其所属块。

## Output

`analyze` 返回 `{ ok, entries, module_count, kept_count, retained_symbols, retained_count, eliminated_symbols, eliminated_count, conflicts, externals, side_effect_order, dropped_modules, chunks, source_bytes, total_bytes, shake_ratio, digest }`。

- `entries` 为归一后的入口路径，保持传入顺序；`module_count` 为从入口可达的模块数，`kept_count` 为最终进入分块的模块数。
- `retained_symbols` 与 `eliminated_symbols` 为 `[{ module, names }]`，只覆盖可达模块的顶层声明名（默认导出记作 `default`），`names` 按字典序，条目按模块路径字典序，空的不出现；两个计数为各自 `names` 总条数。
- `conflicts` 为 `[{ module, name, sources }]`，`sources` 为 `原始模块路径:原始局部名` 的字典序列表；按 `module` 再 `name` 排序。
- `side_effect_order` 为仍有副作用语句要执行的模块路径，按全局拓扑序；`dropped_modules` 为可达但整体消除的模块路径，按字典序。
- `chunks` 为 `[{ name, entries, modules, bytes }]`，`bytes` 是块内各模块保留语句去除首尾空白后的 UTF-8 字节数之和，每条语句另计一个换行。
- `source_bytes` 为可达模块源文本字节数之和，`shake_ratio` 为消除符号数占符号总数的比例保留六位小数，符号总数为零时取 `0`。
- `digest` 为保留清单、消除清单、冲突表、副作用顺序、整体消除模块与分块结果的规范序列化的 SHA-256 十六进制前 16 位，与入口的传入顺序无关。

## Bench

`bench` 自行合成 2000 个模块、含 200 个模块的 `export *` 环路与 4 个入口的标准规模工程并完成一次分析，输出 `{ ok, modules, entries, retained_count, eliminated_count, conflicts, chunks, shake_ratio, digest, seconds }`。`modules` 为 2000，`conflicts` 为 1，`seconds` 不超过 0.60，外部测得的峰值驻留内存不超过 96 MiB。

## Layout

`bin/eshake.mjs` 命令行入口，`src/` 下为分析实现，`examples/shop` 与 `examples/stars` 为样例工程，`tests/test_basic.mjs` 为工程基础测试。
