"""Single-group symmetric quantization prototype."""

import math


def _quantize_basic(weight, scheme):
    columns = len(weight[0])
    values = [value for row in weight for value in row]
    scale = max(abs(value) for value in values) / 7
    codes = [round(value / scale) if scale else 0 for value in values]
    restored = [code * scale for code in codes]

    packed = bytearray()
    for i in range(0, len(codes), 2):
        low = codes[i] + 8
        high = codes[i + 1] + 8 if i + 1 < len(codes) else 0
        packed.append(low | (high << 4))

    errors = [actual - original for actual, original in zip(restored, values)]
    squared_error = sum(error * error for error in errors)
    mse = squared_error / len(values)
    snr = None
    if squared_error:
        signal = sum(value * value for value in values)
        snr = round(10 * math.log10(signal / squared_error), 6)

    rounded = [round(value, 6) for value in restored]
    return {
        "op": "quantize",
        "ok": True,
        "error_code": None,
        "scheme": scheme,
        "num_groups": 1,
        "packed_hex": packed.hex(),
        "dequantized": [rounded[i:i + columns] for i in range(0, len(rounded), columns)],
        "mse": round(mse, 6),
        "rmse": round(math.sqrt(mse), 6),
        "max_abs_err": round(max(abs(error) for error in errors), 6),
        "snr_db": snr,
    }


def run_scenario(operations):
    results = []
    for item in operations:
        if item["op"] == "quantize":
            results.append(_quantize_basic(item["weight"], item["scheme"]))
        elif item["op"] == "merge_audit":
            results.append({
                "op": "merge_audit",
                "ok": False,
                "error_code": "NOT_IMPLEMENTED",
                "mode": item["mode"],
                "merged_dequant": None,
                "mse": None,
                "rmse": None,
                "max_abs_err": None,
                "snr_db": None,
                "output_mse": None,
                "output_cosine": None,
            })
        else:
            raise ValueError("unknown operation")
    return results
