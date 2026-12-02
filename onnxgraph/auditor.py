"""ONNX Protobuf wire-format parser and basic graph auditor."""
import hashlib, math
from pathlib import Path

DTYPE_INFO = {1: ("FLOAT", 4), 6: ("INT32", 4), 7: ("INT64", 8)}


class OnnxError(ValueError):
    """Raised on malformed Protobuf wire format."""


def _varint(buf, pos, end):
    val = shift = 0
    for _ in range(10):
        if pos >= end:
            raise OnnxError("Truncated varint in protobuf stream")
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise OnnxError("Varint exceeds 10 bytes")


def _fields(buf):
    pos, end = 0, len(buf)
    while pos < end:
        tag, pos = _varint(buf, pos, end)
        fno, wt = tag >> 3, tag & 7
        if fno == 0:
            raise OnnxError("Invalid protobuf field number 0")
        if wt == 0:
            val, pos = _varint(buf, pos, end)
        elif wt == 1:
            if pos + 8 > end:
                raise OnnxError("Truncated 64-bit field")
            val, pos = buf[pos : pos + 8], pos + 8
        elif wt == 2:
            ln, pos = _varint(buf, pos, end)
            if pos + ln > end:
                raise OnnxError("Truncated length-delimited field")
            val, pos = buf[pos : pos + ln], pos + ln
        elif wt == 5:
            if pos + 4 > end:
                raise OnnxError("Truncated 32-bit field")
            val, pos = buf[pos : pos + 4], pos + 4
        else:
            raise OnnxError(f"Unsupported protobuf wire type {wt}")
        yield fno, wt, val


def _parse_tensor(raw):
    t = {"dims": [], "data_type": 0, "name": "", "data_location": 0, "raw_data": None}
    for fno, wt, val in _fields(raw):
        if fno == 1 and wt == 0:
            t["dims"].append(val)
        elif fno == 2 and wt == 0:
            t["data_type"] = val
        elif fno == 8 and wt == 2:
            t["name"] = val.decode("utf-8")
        elif fno == 9 and wt == 2:
            t["raw_data"] = bytes(val)
        elif fno == 14 and wt == 0:
            t["data_location"] = val
    return t


def _parse_model(raw):
    m = {"ir_version": 0, "producer_name": "", "opset_imports": [], "graph": None}
    for fno, wt, val in _fields(raw):
        if fno == 1 and wt == 0:
            m["ir_version"] = val
        elif fno == 2 and wt == 2:
            m["producer_name"] = val.decode("utf-8")
        elif fno == 8 and wt == 2:
            dom, ver = "", 0
            for sf, sw, sv in _fields(val):
                if sf == 1 and sw == 2:
                    dom = sv.decode("utf-8")
                elif sf == 2 and sw == 0:
                    ver = sv
            m["opset_imports"].append({"domain": dom, "version": ver})
        elif fno == 7 and wt == 2:
            g = {"name": "", "nodes": [], "initializers": [], "inputs": [], "outputs": []}
            for gf, gw, gv in _fields(val):
                if gf == 1 and gw == 2:
                    nd = {"inputs": [], "outputs": [], "name": "", "op_type": ""}
                    for nf, nw, nv in _fields(gv):
                        if nf == 1 and nw == 2:
                            nd["inputs"].append(nv.decode("utf-8"))
                        elif nf == 2 and nw == 2:
                            nd["outputs"].append(nv.decode("utf-8"))
                        elif nf == 3 and nw == 2:
                            nd["name"] = nv.decode("utf-8")
                        elif nf == 4 and nw == 2:
                            nd["op_type"] = nv.decode("utf-8")
                    g["nodes"].append(nd)
                elif gf == 2 and gw == 2:
                    g["name"] = gv.decode("utf-8")
                elif gf == 5 and gw == 2:
                    g["initializers"].append(_parse_tensor(gv))
                elif gf in (11, 12) and gw == 2:
                    nm = next((vv.decode("utf-8") for vf, vw, vv in _fields(gv) if vf == 1 and vw == 2), "")
                    g["inputs" if gf == 11 else "outputs"].append(nm)
            m["graph"] = g
    if m["graph"] is None:
        raise OnnxError("ModelProto missing required graph field")
    return m


def audit_model(path):
    model = _parse_model(Path(path).read_bytes())
    g, issues, inits = model["graph"], [], []
    defined = set(g["inputs"])
    for t in g["initializers"]:
        defined.add(t["name"])
        info = DTYPE_INFO.get(t["data_type"])
        if info is None:
            issues.append({"code": "INVALID_TENSOR", "message": f"Unsupported dtype {t['data_type']}"})
            inits.append({"name": t["name"], "data_type": f"UNKNOWN({t['data_type']})", "dims": t["dims"], "element_count": 0, "byte_size": 0, "storage": "invalid", "sha256_prefix": None})
            continue
        tname, itemsize = info
        cnt = math.prod(t["dims"]) if t["dims"] else 1
        exp = cnt * itemsize
        raw = t["raw_data"]
        if t["data_location"] == 1:
            inits.append({"name": t["name"], "data_type": tname, "dims": t["dims"], "element_count": cnt, "byte_size": exp, "storage": "external", "sha256_prefix": None})
            continue
        if raw is None or len(raw) != exp:
            issues.append({"code": "INVALID_TENSOR", "message": f"Tensor {t['name']!r}: missing or wrong raw_data size"})
            sha = None
        else:
            sha = hashlib.sha256(raw).hexdigest()[:16]
        inits.append({"name": t["name"], "data_type": tname, "dims": t["dims"], "element_count": cnt, "byte_size": exp, "storage": "raw_data", "sha256_prefix": sha})
    for idx, nd in enumerate(g["nodes"]):
        for inp in nd["inputs"]:
            if inp not in defined:
                issues.append({"code": "UNDEFINED_INPUT", "message": f"Node #{idx} uses undefined input {inp!r}"})
        for out in nd["outputs"]:
            defined.add(out)
    return {
        "valid": not issues, "error": None, "ir_version": model["ir_version"],
        "producer_name": model["producer_name"], "opset_imports": model["opset_imports"],
        "graph_name": g["name"], "inputs": g["inputs"], "outputs": g["outputs"],
        "node_count": len(g["nodes"]), "initializers": inits,
        "external_weights": [], "issues": issues,
    }
