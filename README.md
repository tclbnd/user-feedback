# modelmerge

`python3 -B modelmerge_check.py [--json] <fixture.json>`
Python 3.9+，仅标准库，输出 JSON；退出码 0 全部成功，1 有失败或 fixture 非法，2 用法错误。

## Input

`{jobs:[{id,method,base,models,lambda,density,drop_rate,t}]}`，id 互异非空。
method 取 linear、ties、dare_linear、dare_ties、slerp；base 与 params 为 `{层名:[数]}`。
models 为 `[{name,weight,params,u}]`，name 互异，weight>0 且有限；lambda 缺省 1，slerp 不用。
ties 需 density∈(0,1]；dare_* 需 drop_rate∈[0,1) 及与 params 同形的 u，
u<drop_rate 的分量丢弃，dare_ties 以此代替修剪；slerp 仅 1 个模型与 t∈[0,1]，由 base 插值到该模型。

## Output

`{jobs,ok,failed}` 按输入顺序；成功项 `{id,params,stats,contrib}`，失败项 `{id,error:{code}}`。
params 为合并后参数，stats 为 `{层名:{kept,conflict}}`，kept 为处理后非零任务向量分量占模型数×维度之比，
conflict 为正负分量并存的坐标占维度之比；contrib 为各模型对合并增量的绝对贡献占比（总量 0 时全 0）。
slerp 的 kept、conflict、contrib 为 null。
修剪逐模型逐层保留 |x| 最大的 k=⌈density×n⌉ 个（十进制精确乘积），同值取索引小者。
slerp 单位化点积绝对值 >0.9995 或有零向量时按线性插值。
浮点一律 round(x,6)，-0 记为 0。

## Errors

只报按序首个：BAD_METHOD、BAD_MODELS、BAD_WEIGHT、BAD_DENSITY、BAD_DROP_RATE、BAD_T、
BAD_SHAPE（层或长度与 base 不符、空层、u 缺失或越界）、NON_FINITE（参数或 lambda 非有限数）；
fixture 非法只输出 BAD_FIXTURE。

依据 TIES-Merging（Yadav, NeurIPS 2023）、DARE（Yu, ICML 2024）、SLERP（Shoemake 1985）。
