"""汇总活动排序和实验分组。

Qini 曲线只在同分块的边界打点：同分时无论名单内部怎么换行，截点上的
两组累计规模与收益都不变。每个截点用当时处理组/对照组的实际规模折算
对照收益，缺一组的截点记 null，图表跳过该段后继续。
"""

import math


class UpliftError(ValueError):
    """包含报告错误码的异常。"""


def _finite_number(value):
    # bool 是 int 的子类，排序分和收益不接收布尔值。
    return type(value) in (int, float) and math.isfinite(value)


def _read_columns(doc):
    if not isinstance(doc, dict):
        raise UpliftError("BAD_FIXTURE")
    score = doc.get("score")
    treatment = doc.get("treatment")
    outcome = doc.get("outcome")
    if not all(isinstance(col, list) for col in (score, treatment, outcome)):
        raise UpliftError("BAD_RECORDS")
    if not score or len(score) != len(treatment) or len(score) != len(outcome):
        raise UpliftError("BAD_RECORDS")
    if not all(_finite_number(value) for value in score + outcome):
        raise UpliftError("BAD_RECORDS")
    if any(value not in (0, 1) for value in treatment):
        raise UpliftError("BAD_RECORDS")
    if not any(treatment) or all(treatment):
        # 两个试验组都要有样本，否则无法折算组间增益。
        raise UpliftError("BAD_RECORDS")
    return score, treatment, outcome


def _read_params(doc, size):
    params = doc.get("params", {})
    if not isinstance(params, dict):
        raise UpliftError("BAD_PARAMS")
    bins = params.get("bins", min(size, 10))
    if type(bins) is not int or not 1 <= bins <= size:
        raise UpliftError("BAD_PARAMS")
    threshold = params.get("smd_threshold", 0.1)
    if not _finite_number(threshold) or threshold <= 0:
        raise UpliftError("BAD_PARAMS")
    return bins, float(threshold)


def _read_covariates(doc, size):
    covariates = doc.get("covariates", {})
    if covariates is None:
        return {}
    if not isinstance(covariates, dict):
        raise UpliftError("BAD_COVARIATES")
    columns = {}
    for name, column in covariates.items():
        if not isinstance(column, list) or len(column) != size:
            raise UpliftError("BAD_COVARIATES")
        if not all(_finite_number(value) for value in column):
            raise UpliftError("BAD_COVARIATES")
        columns[name] = column
    return columns


def _sorted_order(score):
    # 稳定排序：同分保持原表顺序，结果可复跑；曲线只在同分块边界打点，
    # 因此块内换序不会改变任何截点数值。
    return sorted(range(len(score)), key=lambda index: (-score[index], index))


def _tie_boundaries(order, score):
    """每个同分块结束处的累计人数，即曲线允许落的截点。"""
    boundaries = []
    run_length = 0
    previous = None
    for position, index in enumerate(order, 1):
        value = score[index]
        if run_length and value != previous:
            boundaries.append(position - 1)
        run_length += 1
        previous = value
    boundaries.append(len(order))
    return boundaries


def _rank_curve(order, score, treatment, outcome):
    """按同分块截点累计 Qini 与组内均值差增益曲线。"""
    points = [{"size": 0, "qini": 0.0, "uplift": 0.0, "random": 0.0}]
    boundary_set = set(_tie_boundaries(order, score))
    n_treated = n_control = 0
    sum_treated = sum_control = 0.0
    for position, index in enumerate(order, 1):
        if treatment[index]:
            n_treated += 1
            sum_treated += outcome[index]
        else:
            n_control += 1
            sum_control += outcome[index]
        if position not in boundary_set:
            continue
        if n_treated and n_control:
            # 用截点上两组的实际规模 n1/n0 折算对照收益。
            qini = sum_treated - (n_treated / n_control) * sum_control
            uplift = sum_treated / n_treated - sum_control / n_control
        else:
            # 该截点暂时缺一组：留空，由面积与画图逻辑跳过此段。
            qini = uplift = None
        points.append({"size": position, "qini": qini, "uplift": uplift, "random": None})
    return points


def _trapezoid_area(points, key, unit):
    """按横轴单位 unit 做梯形积分；null 段整段跳过并连接两侧有限点。"""
    total = 0.0
    last_x = last_value = None
    for point in points:
        value = point[key]
        if value is None:
            continue
        x = point["size"] / unit
        if last_x is not None:
            total += (x - last_x) * (last_value + value) / 2.0
        last_x, last_value = x, value
    return total


def _bucket_summary(order, treatment, outcome, count, treated_share):
    """从高到低做等人数分桶，余数补在最前面的桶。"""
    total = len(order)
    base, extra = divmod(total, count)
    weight_treated = 1.0 / treated_share
    weight_control = -1.0 / (1.0 - treated_share)
    buckets = []
    cursor = 0
    for bucket_index in range(count):
        width = base + (1 if bucket_index < extra else 0)
        rows = order[cursor:cursor + width]
        cursor += width
        n_treated = n_control = 0
        sum_treated = sum_control = 0.0
        transformed = []
        for index in rows:
            if treatment[index]:
                weight = weight_treated
                n_treated += 1
                sum_treated += outcome[index]
            else:
                weight = weight_control
                n_control += 1
                sum_control += outcome[index]
            # Transformed Outcome：按全表投放比例 p 加权，期望等于个体增益。
            transformed.append(weight * outcome[index])
        uplift = (
            sum_treated / n_treated - sum_control / n_control
            if n_treated and n_control
            else None
        )
        buckets.append({
            "size": width,
            "n_treatment": n_treated,
            "n_control": n_control,
            "uplift": uplift,
            "to_uplift": math.fsum(transformed) / width,
        })
    return buckets


def _violations(buckets, key):
    """标出比上一个有效桶还高（违反降序）的桶索引，null 桶跳过。"""
    marks = []
    previous = None
    for index, bucket in enumerate(buckets):
        value = bucket[key]
        if value is not None:
            if previous is not None and value > previous:
                marks.append(index)
            previous = value
    return marks


def _sample_variance(values, indices, mean, count):
    if count < 2:
        return 0.0
    return math.fsum((values[i] - mean) ** 2.0 for i in indices) / (count - 1)


def _smd_columns(covariates, treatment):
    treated_index = [i for i, flag in enumerate(treatment) if flag]
    control_index = [i for i, flag in enumerate(treatment) if not flag]
    n_treated = len(treated_index)
    n_control = len(control_index)
    result = {}
    for name, values in covariates.items():
        mean_treated = math.fsum(values[i] for i in treated_index) / n_treated
        mean_control = math.fsum(values[i] for i in control_index) / n_control
        var_treated = _sample_variance(values, treated_index, mean_treated, n_treated)
        var_control = _sample_variance(values, control_index, mean_control, n_control)
        denominator = n_treated + n_control - 2
        if denominator <= 0:
            result[name] = None
            continue
        pooled_variance = (
            (n_treated - 1) * var_treated + (n_control - 1) * var_control
        ) / denominator
        if pooled_variance <= 0.0:
            # 常量列无法标准化，记 null 而不是误判为失衡。
            result[name] = None
        else:
            result[name] = (mean_treated - mean_control) / math.sqrt(pooled_variance)
    return result


def evaluate(doc):
    score, treatment, outcome = _read_columns(doc)
    size = len(score)
    bins, smd_threshold = _read_params(doc, size)
    covariates = _read_covariates(doc, size)

    order = _sorted_order(score)
    curve = _rank_curve(order, score, treatment, outcome)

    # 随机线：连接起点 (0, 0) 与最后一个截点 (N, qini_final)。
    qini_final = curve[-1]["qini"]
    for point in curve:
        point["random"] = point["size"] * qini_final / size

    # 两块梯形面积按人数积分；AUUC 另按覆盖比例积分，字段互不混用。
    qini_area = _trapezoid_area(curve, "qini", 1.0)
    random_area = _trapezoid_area(curve, "random", 1.0)
    auuc = _trapezoid_area(curve, "uplift", float(size))

    n_treated = sum(treatment)
    qini_coefficient = (qini_area - random_area) / (size * n_treated)

    treated_share = n_treated / size
    buckets = _bucket_summary(order, treatment, outcome, bins, treated_share)
    violations = _violations(buckets, "uplift")
    to_violations = _violations(buckets, "to_uplift")

    smd = _smd_columns(covariates, treatment)
    imbalanced = [
        name
        for name, value in smd.items()
        if value is not None and abs(value) > smd_threshold
    ]

    return {
        "n": size,
        "n_treatment": n_treated,
        "n_control": size - n_treated,
        "curve_points": len(curve),
        "curve": curve,
        "qini_final": qini_final,
        "qini_area": qini_area,
        "random_area": random_area,
        "qini_coefficient": qini_coefficient,
        "auuc": auuc,
        "buckets": buckets,
        "monotonic": not violations,
        "violations": violations,
        "to_monotonic": not to_violations,
        "to_violations": to_violations,
        "smd": smd,
        "imbalanced": imbalanced,
    }
