# ialsrec

隐式反馈推荐的矩阵分解审计模块：用点击、播放这类计数训练用户与物品因子，
记录每轮目标函数，给存量用户出推荐，并把新用户折叠进已训练好的物品因子。

    python3 ialsrec_check.py <fixture.json>

仅用 Python 3.9+ 标准库，读取 UTF-8，输出单行 JSON。
成功退出 0，数据错误退出 1，用法错误退出 2。

## 夹具

- n_users、n_items：正整数；interactions 为 [u, i, r] 数组，r 为非负计数，
  同一对多次出现时累加，累计为 0 视为未交互。
- model：factors、alpha（不小于 0）、reg（大于 0）、iters（可为 0）；
  scaling 为 linear（缺省）或 log，log 另用 epsilon（大于 0，缺省 1）。
- init：users、items 两个初始因子矩阵，行数分别为 n_users、n_items，列数为 factors。
- query 可选：topk（不超过 n_items）、users（存量用户编号）、fold_in（每个新用户一组 [i, r]）。

## 报告

n_users、n_items、factors；loss 为初始因子及每轮之后的目标函数值，共 iters+1 项；
users、items 为终版因子；recommendations 按 users 顺序给出 user、items、scores；
fold_in 按顺序给出 factor、items、scores，物品因子保持不变。
推荐只在该用户没有交互过的物品里选，按得分降序，并列取较小编号。
每轮先更新全部用户因子，再更新物品因子。

遵循 Hu、Koren、Volinsky 的隐式反馈协同过滤（ICDM 2008）。

错误码：BAD_FIXTURE、BAD_INTERACTIONS、BAD_MODEL、BAD_INIT、BAD_QUERY。
