# orderbook

`python3 orderbook.py request.json` 读 UTF-8 JSON，stdout 输出 JSON。
退出 0 回放成功，1 输入错误，2 CLI 用法错误。`?` 表示可选。

## 输入
- `{events:Event[]}`，按数组顺序执行。
- 下单 `{op:"add",id:str,owner:str,side:"buy"|"sell",price:int,qty:int,peak?:int,tif?:str,stp?:str}`。
- 撤单 `{op:"cancel",id:str}`；标识非空，整个订单流不可重复下单 ID。
- price 为正整数跳，qty/peak 为正整数手，peak ≤ qty，默认等于 qty。
- tif 为 GTC（默认）、IOC、FOK、POST_ONLY。
- stp 为 cancel_new（默认）、cancel_old、cancel_both、decrement。

## 输出
- `{results:Result[],book:{bids:LevelOrder[],asks:LevelOrder[]}}`。
- Result `{id:str,status:str,filled:int,resting:int,canceled:int,trades:Trade[],stp:Prevention[],reason?:str}`。
- status 为 filled/resting/canceled/rejected，拒绝原因 duplicate/unknown/cannot_fill/would_cross。
- Trade `{maker:str,price:int,qty:int}`；Prevention `{maker:str,mode:str,qty:int}`。
- LevelOrder `{id:str,owner:str,price:int,qty:int,visible:int}`，qty 为全部剩余，按撮合优先级排列。
- 失败 `{error:{code:str}}`。

## 撮合口径
- 价格优先，同价先进先出，按 maker 价格成交；冰山切片用尽后补量并排到同价队尾。
- 进单以全部剩余撮合，只有挂入盘口的余量受 peak 限制。每个切片成交单独记一笔。
- IOC 撤余量；FOK 要求整量真实成交，失败时盘口不变；POST_ONLY 一旦触价即拒绝。
- STP 取进单模式。cancel_new 撤进单余量，cancel_old 撤挂单全部余量，cancel_both 两边全撤。
- decrement 按进单余量与挂单可见量中较小者双边扣减，这不计为成交。
- Prevention.qty 为进单撤量；cancel_old 时为挂单撤量。撤单 Result.canceled 含隐藏量。

## 错误码与章节
- BAD_REQUEST、BAD_EVENT；业务拒绝见 Result.reason。
- 参照 Coinbase Exchange Matching Engine 的 Price-time priority、Self-trade prevention 和 Price improvement；以本页组合口径为准。
