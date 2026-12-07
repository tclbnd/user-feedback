"""稀疏自编码器审计：JumpReLU / TopK 前向、重构统计、死特征重采样与特征吸收分析。

仅使用 Python 3.9+ 标准库。

前向定义遵循：
- Rajamanoharan 等（2024）JumpReLU SAE：``pre = W_enc·x + b_enc``，
  当 ``pre >= threshold`` 时保留原始 pre 激活，否则置零；
- Gao 等（2024）TopK SAE：在以 ``b_dec`` 为中心的输入上计算
  ``pre = W_enc·(x - b_dec) + b_enc``，取最大的 k 个原始 pre 值，
  并列时按特征编号升序取舍；
- Bricken 等（2023）《Towards Monosemanticity》的死特征损失加权重采样；
- Chanin 等（2024）的特征吸收判定。
"""

import math


class SAEError(ValueError):
    """携带错误码的输入错误。"""


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _vector(raw, code):
    if not isinstance(raw, list) or not all(_finite(v) for v in raw):
        raise SAEError(code)
    return [float(v) for v in raw]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _norm(a):
    return math.sqrt(_dot(a, a))


def _cosine(a, b):
    """两个等长向量的余弦相似度；零向量无法定义时记为 0。"""
    na = _norm(a)
    nb = _norm(b)
    if na == 0.0 or nb == 0.0:
        return 0.0
    return _dot(a, b) / (na * nb)


def _parse_sae(raw):
    if not isinstance(raw, dict):
        raise SAEError("BAD_SAE")
    arch = raw.get("arch")
    if arch not in ("jumprelu", "topk"):
        raise SAEError("BAD_SAE")

    w_enc_raw = raw.get("W_enc")
    w_dec_raw = raw.get("W_dec")
    if not isinstance(w_enc_raw, list) or not isinstance(w_dec_raw, list):
        raise SAEError("BAD_SAE")
    W_enc = [_vector(row, "BAD_SAE") for row in w_enc_raw]
    W_dec = [_vector(row, "BAD_SAE") for row in w_dec_raw]
    d_sae = len(W_enc)
    if d_sae == 0 or len(W_dec) != d_sae:
        raise SAEError("BAD_SAE")

    d_in = len(W_enc[0])
    if d_in == 0:
        raise SAEError("BAD_SAE")
    if any(len(row) != d_in for row in W_enc) or any(len(row) != d_in for row in W_dec):
        raise SAEError("BAD_SAE")

    b_enc = _vector(raw.get("b_enc"), "BAD_SAE")
    b_dec = _vector(raw.get("b_dec"), "BAD_SAE")
    if len(b_enc) != d_sae or len(b_dec) != d_in:
        raise SAEError("BAD_SAE")

    sae = {
        "arch": arch,
        "W_enc": W_enc,
        "W_dec": W_dec,
        "b_enc": b_enc,
        "b_dec": b_dec,
        "d_in": d_in,
        "d_sae": d_sae,
    }

    if arch == "jumprelu":
        threshold = _vector(raw.get("threshold"), "BAD_SAE")
        if len(threshold) != d_sae or any(t < 0.0 for t in threshold):
            raise SAEError("BAD_SAE")
        sae["threshold"] = threshold
    else:
        k = raw.get("k")
        if not isinstance(k, int) or isinstance(k, bool) or not (1 <= k <= d_sae):
            raise SAEError("BAD_SAE")
        sae["k"] = k

    return sae


def encode(sae, x):
    """返回 {特征编号: 激活值}，严格按架构对应的论文前向定义。"""
    if sae["arch"] == "jumprelu":
        codes = {}
        for i, (row, bias, theta) in enumerate(
            zip(sae["W_enc"], sae["b_enc"], sae["threshold"])
        ):
            pre = _dot(row, x) + bias
            # JumpReLU：pre 越过阈值才放行，激活值为原始 pre（含边界 >=）。
            if pre >= theta:
                codes[i] = pre
        return codes

    # TopK（Gao et al., 2024）：编码器作用在以 b_dec 中心化的输入上，
    # 取 pre 最大的 k 个；pre 相等时编号更小的特征优先（确定性并列取舍）。
    centered = [xv - bd for xv, bd in zip(x, sae["b_dec"])]
    pre = [
        _dot(row, centered) + bias
        for row, bias in zip(sae["W_enc"], sae["b_enc"])
    ]
    order = sorted(range(sae["d_sae"]), key=lambda i: (-pre[i], i))
    return {i: pre[i] for i in order[: sae["k"]]}


def decode(sae, codes):
    out = list(sae["b_dec"])
    for i, value in codes.items():
        row = sae["W_dec"][i]
        for d, weight in enumerate(row):
            out[d] += value * weight
    return out


def _code_list(codes):
    return [{"feature": i, "value": codes[i]} for i in sorted(codes)]


def _weighted_pick(cumulative, u):
    """以均匀数 u∈[0,1) 在损失质量的累积分布上做逆 CDF 抽样。"""
    for j, cum in enumerate(cumulative):
        if u <= cum:
            return j
    return len(cumulative) - 1


def _parse_resample(raw, n_dead):
    if not isinstance(raw, dict):
        raise SAEError("BAD_RESAMPLE")
    draws_raw = raw.get("draws")
    if not isinstance(draws_raw, list):
        raise SAEError("BAD_RESAMPLE")
    draws = []
    for u in draws_raw:
        if not _finite(u):
            raise SAEError("BAD_RESAMPLE")
        u = float(u)
        if not (0.0 <= u < 1.0):
            raise SAEError("BAD_RESAMPLE")
        draws.append(u)
    # draws 按死特征编号升序逐个取用，数量须与死特征数一一对应。
    if len(draws) != n_dead:
        raise SAEError("BAD_RESAMPLE")
    return draws


def _build_resample_report(sae, inputs, sse_list, counts, dead, raw):
    """执行死特征损失加权重采样，返回 loss_mass / alive_enc_norm / assignments。"""
    draws = _parse_resample(raw, len(dead))
    n = len(inputs)
    d_in = sae["d_in"]

    total_loss = sum(sse_list)
    if total_loss > 0.0:
        loss_mass = [loss / total_loss for loss in sse_list]
    else:
        # 所有样本损失同为 0 时损失加权退化為均匀抽样。
        loss_mass = [1.0 / n] * n
    cumulative = []
    acc = 0.0
    for mass in loss_mass:
        acc += mass
        cumulative.append(acc)

    alive = [i for i, count in enumerate(counts) if count > 0]
    alive_enc_norm = [_norm(sae["W_enc"][i]) for i in alive]

    assignments = []
    for feature, u in zip(dead, draws):
        sample = _weighted_pick(cumulative, u)
        center = [inputs[sample][d] - sae["b_dec"][d] for d in range(d_in)]
        direction_norm = _norm(center)
        if direction_norm == 0.0:
            new_vector = [0.0] * d_in
        else:
            new_vector = [value / direction_norm for value in center]
        # 论文流程：新解码器取归一化的采样方向，新编码器绑定同一方向，
        # 编码器偏置重置为 0，供训练侧热启动。
        assignments.append(
            {
                "feature": feature,
                "sample": sample,
                "W_enc": list(new_vector),
                "W_dec": list(new_vector),
                "b_enc": 0.0,
            }
        )

    return {
        "loss_mass": loss_mass,
        "alive_enc_norm": alive_enc_norm,
        "assignments": assignments,
    }


def _parse_absorption(raw, n_inputs, d_in):
    if not isinstance(raw, dict):
        raise SAEError("BAD_ABSORPTION")
    probe = _vector(raw.get("probe"), "BAD_ABSORPTION")
    if len(probe) != d_in:
        raise SAEError("BAD_ABSORPTION")

    labels_raw = raw.get("labels")
    if (
        not isinstance(labels_raw, list)
        or len(labels_raw) != n_inputs
        or not all(isinstance(label, bool) for label in labels_raw)
    ):
        raise SAEError("BAD_ABSORPTION")

    main_cos = raw.get("main_cos")
    absorb_cos = raw.get("absorb_cos")
    if not _finite(main_cos) or not _finite(absorb_cos):
        raise SAEError("BAD_ABSORPTION")
    main_cos = float(main_cos)
    absorb_cos = float(absorb_cos)
    if not (-1.0 <= main_cos <= 1.0 and -1.0 <= absorb_cos <= 1.0):
        raise SAEError("BAD_ABSORPTION")
    return probe, labels_raw, main_cos, absorb_cos


def _build_absorption(sae, codes, raw, n_inputs):
    probe, labels, main_cos, absorb_cos = _parse_absorption(
        raw, n_inputs, sae["d_in"]
    )
    d_sae = sae["d_sae"]
    cosine = [_cosine(sae["W_dec"][i], probe) for i in range(d_sae)]

    # 主特征：解码器方向与概念方向强对齐（>= main_cos）。
    main_features = [i for i in range(d_sae) if cosine[i] >= main_cos]
    main_set = set(main_features)
    # 吸收特征：其余与概念方向达到 absorb_cos 对齐阈值的特征。
    absorbing_features = [
        i
        for i in range(d_sae)
        if i not in main_set and cosine[i] >= absorb_cos
    ]

    positives = [i for i, label in enumerate(labels) if label]
    false_negatives = []
    absorbed = []
    absorber_set = set(absorbing_features)

    for sample in positives:
        active = codes[sample]
        if any(feature in active for feature in main_features):
            continue  # 主特征成功检出该正例。
        # 主特征漏检。
        false_negatives.append(sample)
        if any(feature in active for feature in absorber_set):
            # 漏检正例被其他对齐特征接管。
            absorbed.append(sample)

    absorption_rate = (
        len(absorbed) / len(positives) if positives else None
    )
    return {
        "main_features": main_features,
        "positives": positives,
        "false_negatives": false_negatives,
        "absorbed": absorbed,
        "absorption_rate": absorption_rate,
        "absorbing_features": absorbing_features,
    }


def evaluate(doc):
    if not isinstance(doc, dict):
        raise SAEError("BAD_FIXTURE")
    sae = _parse_sae(doc.get("sae"))
    d_in = sae["d_in"]
    d_sae = sae["d_sae"]

    raw_inputs = doc.get("inputs")
    if not isinstance(raw_inputs, list) or not raw_inputs:
        raise SAEError("BAD_INPUT")
    inputs = []
    for row in raw_inputs:
        vector = _vector(row, "BAD_INPUT")
        if len(vector) != d_in:
            raise SAEError("BAD_INPUT")
        inputs.append(vector)
    n = len(inputs)

    codes = []
    sse_list = []
    total_sse = 0.0
    for x in inputs:
        active = encode(sae, x)
        recon = decode(sae, active)
        codes.append(active)
        sse = sum((a - b) ** 2 for a, b in zip(x, recon))
        sse_list.append(sse)
        total_sse += sse

    # mse：逐元素均方误差（批 × 输入维）。
    mse = total_sse / (n * d_in)

    # FVU：未解释方差比例 = 重构平方误差和 / 输入相对逐维均值的方差和。
    means = [sum(x[d] for x in inputs) / n for d in range(d_in)]
    variance_sum = sum(
        (x[d] - means[d]) ** 2 for x in inputs for d in range(d_in)
    )
    fvu = total_sse / variance_sum if variance_sum > 0.0 else None

    counts = [
        sum(1 for code in codes if feature in code)
        for feature in range(d_sae)
    ]
    dead = [i for i, count in enumerate(counts) if count == 0]

    report = {
        "arch": sae["arch"],
        "n_inputs": n,
        "d_in": d_in,
        "d_sae": d_sae,
        "codes": [_code_list(code) for code in codes],
        "mse": mse,
        "fvu": fvu,
        "l0": sum(len(code) for code in codes) / n,
        "fire_rate": [count / n for count in counts],
        "dead": dead,
        "resample": None,
        "absorption": None,
    }

    raw_resample = doc.get("resample")
    if raw_resample is not None:
        report["resample"] = _build_resample_report(
            sae, inputs, sse_list, counts, dead, raw_resample
        )

    raw_absorption = doc.get("absorption")
    if raw_absorption is not None:
        report["absorption"] = _build_absorption(
            sae, codes, raw_absorption, n
        )

    return report
