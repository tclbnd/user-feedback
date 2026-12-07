"""物品协同过滤召回审计：Swing 与 Adjusted Cosine 相似度、近邻截断与召回汇总。

计算口径以 README.md 与原论文为准：
- Swing（Yang 等, arXiv:2010.05525）：对物品对 (i, j) 的共同用户集合中的
  *无序* 用户对 (u, v) 累加 1/(alpha + |I_u ∩ I_v|)，每个无序用户对只计一次；
- Adjusted Cosine（Sarwar 等, WWW 2001）：以物品自身评分均值中心化后的
  调整余弦，分子取共同用户，两个平方和取各物品的全部评分用户；
- penalty="iuf" 时用户权重 w_u = 1 / ln(1 + |I_u|)：Swing 用户对的两人各乘
  一次权重；余弦的分子与两个平方和逐项乘该用户权重。

近邻与召回均只保留 round(score, 12) 为正的结果，按 round(score, 12) 降序、
同分取较小编号排序；近邻截断到 params.neighbors，召回只使用各物品截断后的
近邻，候选得分为相似度之和并跳过用户已交互物品。
"""

import math
from itertools import combinations

ROUND_DIGITS = 12


class CFError(ValueError):
    """携带错误码的输入错误。"""


def _finite(value):
    """有限数值；bool 是 int 子类，需显式排除。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _positive_int(value):
    return type(value) is int and value >= 1


def _user_id(value, n_users):
    return type(value) is int and 0 <= value < n_users


def _item_id(value, n_items):
    return type(value) is int and 0 <= value < n_items


def _canonical(score):
    """判正与排序使用的 12 位小数口径。"""
    return round(score, ROUND_DIGITS)


def _parse_interactions(raw, n_users, n_items):
    if not isinstance(raw, list):
        raise CFError("BAD_INTERACTIONS")
    ratings = {}
    for entry in raw:
        if not isinstance(entry, list) or len(entry) != 3:
            raise CFError("BAD_INTERACTIONS")
        u, i, r = entry
        if not _user_id(u, n_users) or not _item_id(i, n_items) or not _finite(r):
            raise CFError("BAD_INTERACTIONS")
        key = (u, i)
        if key in ratings:
            # README 约定同一 (u, i) 不得重复
            raise CFError("BAD_INTERACTIONS")
        ratings[key] = float(r)
    return ratings


def _parse_params(raw, method):
    if method not in ("swing", "adjusted_cosine"):
        raise CFError("BAD_METHOD")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise CFError("BAD_PARAMS")
    alpha = raw.get("alpha", 1.0)
    penalty = raw.get("penalty", "none")
    neighbors = raw.get("neighbors")
    min_common = raw.get("min_common", 1)
    if not _finite(alpha) or alpha < 0:
        raise CFError("BAD_PARAMS")
    if penalty not in ("none", "iuf"):
        raise CFError("BAD_PARAMS")
    if not _positive_int(neighbors):
        raise CFError("BAD_PARAMS")
    if not _positive_int(min_common):
        raise CFError("BAD_PARAMS")
    return {
        "alpha": float(alpha),
        "penalty": penalty,
        "neighbors": neighbors,
        "min_common": min_common,
    }


def _parse_query(doc, n_users, n_items):
    targets = doc.get("targets", [])
    if not isinstance(targets, list) or any(not _item_id(t, n_items) for t in targets):
        raise CFError("BAD_QUERY")
    recommend = None
    raw_rec = doc.get("recommend")
    if raw_rec is not None:
        if not isinstance(raw_rec, dict):
            raise CFError("BAD_QUERY")
        topk = raw_rec.get("topk")
        users = raw_rec.get("users")
        if not _positive_int(topk) or not isinstance(users, list) or any(
            not _user_id(u, n_users) for u in users
        ):
            raise CFError("BAD_QUERY")
        recommend = {"users": list(users), "topk": topk}
    return targets, recommend


def rank_positive(scored, limit):
    """过滤非正分并按口径排序、截断。

    scored 为 (item_id, score_or_None) 的可迭代对象；返回 [(id, raw_score), ...]。
    判正与排序都以 round(score, 12) 为准：得分降序，并列取较小编号。
    """
    kept = []
    for item, score in scored:
        if score is None or _canonical(score) <= 0:
            continue
        kept.append((item, score))
    kept.sort(key=lambda pair: (-_canonical(pair[1]), pair[0]))
    return kept[:limit]


class Graph:
    def __init__(self, ratings, method, params):
        self.ratings = ratings
        self.method = method
        self.alpha = params.get("alpha", 1.0)
        self.penalty = params.get("penalty", "none")
        self.neighbor_k = params["neighbors"]
        self.min_common = params.get("min_common", 1)

        self.user_items = {}
        self.item_users = {}
        for u, i in ratings:
            self.user_items.setdefault(u, set()).add(i)
            self.item_users.setdefault(i, set()).add(u)

        if self.penalty == "iuf":
            # IUF 用户权重 1/ln(1+|I_u|)，活跃度（交互物品数）越高权重越低
            self.user_weight = {
                u: 1.0 / math.log(1.0 + len(items))
                for u, items in self.user_items.items()
            }
        else:
            self.user_weight = {u: 1.0 for u in self.user_items}

        self._similarity_cache = {}
        self._neighbors_cache = {}
        self._mean_cache = {}

    def weight(self, u):
        return self.user_weight.get(u, 1.0)

    def item_mean(self, i):
        if i not in self._mean_cache:
            raters = self.item_users.get(i, ())
            self._mean_cache[i] = sum(self.ratings[(u, i)] for u in raters) / len(raters)
        return self._mean_cache[i]

    def swing(self, common):
        """Swing 得分：共同用户中的无序不同用户对各贡献一次。"""
        total = 0.0
        for u, v in combinations(sorted(common), 2):
            overlap = len(self.user_items[u] & self.user_items[v])
            total += self.weight(u) * self.weight(v) / (self.alpha + overlap)
        return total

    def adjusted_cosine(self, i, j, common):
        """Adjusted Cosine：物品均值中心化后的余弦。

        分子在共同用户上求和；两个平方和分别在物品 i/j 的全部评分用户上求和；
        iuf 开启时每个用户项都乘该用户的 IUF 权重。
        """
        mean_i = self.item_mean(i)
        mean_j = self.item_mean(j)
        centered_i = {u: self.ratings[(u, i)] - mean_i for u in self.item_users[i]}
        centered_j = {u: self.ratings[(u, j)] - mean_j for u in self.item_users[j]}

        numerator = 0.0
        for u in sorted(common):
            numerator += self.weight(u) * centered_i[u] * centered_j[u]

        norm_i = 0.0
        for u in sorted(centered_i):
            value = centered_i[u]
            norm_i += self.weight(u) * value * value

        norm_j = 0.0
        for u in sorted(centered_j):
            value = centered_j[u]
            norm_j += self.weight(u) * value * value

        if norm_i == 0.0 or norm_j == 0.0:
            return 0.0
        return numerator / math.sqrt(norm_i * norm_j)

    def similarity(self, i, j):
        if i == j:
            return 1.0
        key = (i, j) if i < j else (j, i)
        if key in self._similarity_cache:
            return self._similarity_cache[key]
        common = self.item_users.get(i, set()) & self.item_users.get(j, set())
        if len(common) < self.min_common:
            result = None
        elif self.method == "swing":
            result = self.swing(common)
        else:
            result = self.adjusted_cosine(i, j, common)
        self._similarity_cache[key] = result
        return result

    def truncated_neighbors(self, i):
        """物品 i 的正分近邻：确定性排序后截断到 params.neighbors。"""
        if i in self._neighbors_cache:
            return self._neighbors_cache[i]
        candidates = set()
        for u in self.item_users.get(i, ()):
            candidates.update(self.user_items.get(u, ()))
        candidates.discard(i)
        scored = ((j, self.similarity(i, j)) for j in sorted(candidates))
        result = rank_positive(scored, self.neighbor_k)
        self._neighbors_cache[i] = result
        return result

    def neighbors(self, i):
        """旧方法名兼容入口，语义同 truncated_neighbors。"""
        return self.truncated_neighbors(i)


def recall(graph, users, topk):
    """截断近邻召回汇总。

    对每个用户依次取其已交互物品的截断近邻，候选得分=各近邻相似度之和，
    跳过用户已交互的物品；再按统一口径判正、排序并截断 topk。
    """
    results = []
    for u in users:
        seen = graph.user_items.get(u, set())
        totals = {}
        for i in sorted(seen):
            for j, sim in graph.truncated_neighbors(i):
                if j in seen:
                    continue
                totals[j] = totals.get(j, 0.0) + sim
        ranked = rank_positive(totals.items(), topk)
        results.append({
            "user": u,
            "ids": [j for j, _ in ranked],
            "scores": [score for _, score in ranked],
        })
    return results


def evaluate(doc):
    if not isinstance(doc, dict):
        raise CFError("BAD_FIXTURE")
    n_users = doc.get("n_users")
    n_items = doc.get("n_items")
    if type(n_users) is not int or n_users < 1 or type(n_items) is not int or n_items < 1:
        raise CFError("BAD_INTERACTIONS")

    ratings = _parse_interactions(doc.get("interactions"), n_users, n_items)
    params = _parse_params(doc.get("params"), doc.get("method"))
    targets, recommend = _parse_query(doc, n_users, n_items)

    graph = Graph(ratings, doc["method"], params)

    pairs = 0
    for i in range(n_items):
        for j in range(i + 1, n_items):
            score = graph.similarity(i, j)
            if score is not None and _canonical(score) > 0:
                pairs += 1

    neighbors = []
    for target in targets:
        found = graph.truncated_neighbors(target)
        neighbors.append({
            "item": target,
            "ids": [j for j, _ in found],
            "scores": [score for _, score in found],
        })

    recommendations = (
        recall(graph, recommend["users"], recommend["topk"]) if recommend is not None else []
    )

    return {
        "method": doc["method"],
        "n_users": n_users,
        "n_items": n_items,
        "pairs": pairs,
        "neighbors": neighbors,
        "recommendations": recommendations,
    }
