# layoutseq — 多模态文档版面多栏阅读顺序重排与跨页续接合并引擎

## 运行入口

```bash
python3 -B layoutseq_check.py fixtures/basic_layout.json [更多样例.json ...]
python3 -B -m unittest discover -s tests
```

- 无命令行参数时打印用法并返回退出码 `2`。
- stdout 输出 JSON 数组，每个元素格式：`{"file": "<文件名>", "name": "<用例名>", "valid": true|false, "results": [...] | null, "error": null | "<错误信息>"}`。
- 全部 `valid: true` 退出码 `0`，任意 `valid: false` 退出码 `1`。

## 模块导出

`layoutseq` 包需导出：
- `LayoutSchemaError(ValueError)`：页面、坐标框、块类型、表格行列或配置 Schema 违规时抛出。
- `order_page_blocks(page_obj, config=None)`：对单页版面块执行页眉页脚过滤与通栏切带+投影分栏阅读顺序重排。
- `process_document(pages, config=None)`：对整篇多页文档执行阅读顺序重排及跨页段落/表格续接合并。
- `evaluate_case(payload)`：校验顶层用例并执行全部 `operations`。

## 输入 Schema

- 顶层 `name` 为非空字符串，`operations` 为非空列表，每项 `{op:"process", pages:[Page], config?:Config}`。
- `Page` 含 `page`（严格递增的正整数）、`width` 和 `height`（有限正数），以及可为空的 `blocks` 列表。页面列表非空。
- 块含全局唯一、非空且无空白的 `id`，`type` 取 `header`、`footer`、`title`、`paragraph`、`table`、`caption`、`figure`。
- `bbox` 为页内的四个有限数 `[x0,y0,x1,y1]`，宽高为正。数值拒绝布尔。`text` 为字符串，表格可省略并默认 `""`。
- 表格可带 `rows`（非空矩形二维字符串列表）及 `has_header_row`（布尔，默认 `false`；非表格不可设为 `true`）。
- `config` 拒绝未知键。可选 `drop_running_headers_footers` 为布尔（默认 `true`）；可选 `full_width_ratio` 为有限数 `(0,1]`（默认 `0.6`）。

## 阅读顺序与输出

- 通栏块按 `(y0,x0,id)` 排列并划分水平带。带内按严格水平投影重叠分栏，栏从左到右，栏内按 `(y0,x0,id)` 排列。
- 仅在相邻页的保留块边界续接未完段落或列数相同的表格。段落采用适合断词及中英文的连接，表格续接时去除重复表头，非空表格文本用换行连接。
- `process` 返回 `{op:"process", dropped_ids:list[str], page_orders:dict[str, list[str]], merged_blocks:[Block]}`。
- `Block` 为 `{id:str, source_ids:list[str], pages:list[int], type:str, text:str, rows:list[list[str]]|null, has_header_row:bool, deduped_headers:int}`。
- `id` 取首个源块 ID，`source_ids` 按阅读顺序，`pages` 按页码升序。合并块按文档阅读顺序。
- `dropped_ids` 按页序及页内 `(y0,x0,id)` 排列；`page_orders` 用页码字符串作键，值为各页的保留块阅读顺序。
