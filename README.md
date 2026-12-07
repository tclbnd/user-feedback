# swingcf

商品详情页相关推荐的物品协同过滤召回审计模块：在用户交互上计算物品两两相似度，
截取每个物品的近邻，再把用户已交互物品的近邻汇总成召回列表。

    python3 swingcf_check.py <fixture.json>

仅用 Python 3.9+ 标准库，读取 UTF-8，输出单行 JSON。
成功退出 0，数据错误退出 1，用法错误退出 2。

## 夹具

- n_users、n_items：正整数；interactions 为 [u, i, r] 数组，r 为有限评分，
  swing 只看是否交互；同一 (u, i) 不得重复。
- method：swing 或 adjusted_cosine。
- params：alpha（swing 平滑项，不小于 0，缺省 1）；penalty 为 none（缺省）或 iuf，
  iuf 的用户权重为 1/ln(1+|I_u|)，Swing 用户对的两人各乘一次，余弦的分子与两个平方和逐用户相乘；
  neighbors 为每个物品保留的近邻数；min_common 为共同交互用户数下限（缺省 1）。
- targets：要输出近邻的物品；recommend 可选，含 users 与 topk。

## 报告

method、n_users、n_items；pairs 为得分为正的无序物品对数；
neighbors 按 targets 顺序给出 item、ids、scores；recommendations 按 users 顺序给出 user、ids、scores。
Swing 只计不同用户组成的无序对。召回只用各物品截断后的近邻，候选得分为相似度之和，
跳过用户已交互的物品。只保留得分为正的结果，判正与排序都按 round(score, 12) 比较，
得分降序，并列取较小编号。

遵循 Yang 等 Swing（arXiv:2010.05525）与 Sarwar 等基于物品的协同过滤（WWW 2001）。

错误码：BAD_FIXTURE、BAD_INTERACTIONS、BAD_METHOD、BAD_PARAMS、BAD_QUERY。
