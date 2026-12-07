# trueskillx

## CLI

`python3 -B trueskillx_check.py [--json] <fixture.json>`
Python 3.9+，标准库。输出一份 JSON。
退出码 0 成功，1 输入或计算失败，2 用法错误。

## Input

UTF-8 JSON 含 `players`（ID 映射到 `{mu?,sigma?}`）与有序 `events`。
可选 `settings` 默认 `mu=25,sigma=25/3,beta=25/6,tau=25/300`，
以及 `draw_probability=0.1,k=3`。平局概率范围为 [0,1)。
事件含 `kind`（match / quality）、`teams`（ID 数组的数组）、
可选 `weights`（与 teams 同形，缺省全 1，有效范围 (0,1]）。
match 必填 `ranks`，为每队的非负整数名次，小者优先，可并列。

## Output

成功为 `{events,leaderboard,error:null}`，事件顺序与输入相同。
match 输出 `{kind,ratings}`，ratings 为当场 ID 到 `{mu,sigma}` 的映射。
quality 输出 `{kind,match_quality}`，使用该时点的评级，不改变分数。
榜单行含 `player_id,mu,sigma,conservative`，按未舍入的
`mu-k*sigma` 降序，同分按 ID 升序；输出统一舍入六位小数。

## Errors

失败为 `{"error":"CODE"}`。枚举为 INVALID_FIXTURE、INVALID_EVENT、
INVALID_PLAYER、INVALID_TEAMS、UNKNOWN_PLAYER、DUPLICATE_PLAYER、
INVALID_RANKS、INVALID_WEIGHT、INVALID_MU、INVALID_SIGMA、INVALID_BETA、
INVALID_TAU、INVALID_DRAW_PROBABILITY、INVALID_K、NUMERIC_ERROR。

算法依据 Herbrich, Minka & Graepel，TrueSkill（NeurIPS 2006）。
