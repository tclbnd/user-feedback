# prollytree 快照对账

运行 `python3 -B prollytree_check.py fixture.json`。环境为 Python 3.9+，只用标准库。命令读取 UTF-8 JSON，根对象的 `ops` 是按顺序回放的操作数组。快照名和业务键都是字符串，值支持 JSON 原生类型。同名快照可以替换，已存储的节点仍可复用。

- `build` 接收 `name/pairs`，每对为 `[key,value]`，同键保留最后一次写入。返回 `root/height/size`，空树也有根，单层树高度为一。
- `read` 接收 `name`，返回按键排序的 `items`。
- `diff` 接收 `left/right`，返回 `changes/skipped/leaf_reads`。差异项是 `[key,old,new]`，状态用 `found/value` 表示。两个计数分别表示直接跳过的子树和实际读取的叶块。
- `merge` 接收 `base/left/right/name`，返回新快照及 `conflicts`。每项冲突为 `[key,base,left,right]`，三个状态沿用差异接口，冲突键保留基线状态。

报告根字段是按操作排列的 `results` 和仓库内不同内容块总数 `stored`。成功退出 0，输入错误退出 1 并输出 `{"error":"INPUT"}`，用法错误由参数解析器退出 2。嵌入服务时可直接调用 `Store/build/items/diff/merge`。示例位于 `fixtures/`，测试用 `python3 -B -m unittest discover -s tests` 运行。
