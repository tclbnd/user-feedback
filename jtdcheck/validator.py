"""Baseline JTD validator covering basic type and properties checks."""


def check_schema(schema):
    if not isinstance(schema, dict):
        return {"op": "check_schema", "ok": False, "error_code": "INVALID_SCHEMA"}
    return {"op": "check_schema", "ok": True, "error_code": None}


def _val(schema, inst, ipath, spath, errs):
    if inst is None and schema.get("nullable") is True:
        return
    if "type" in schema:
        t = schema["type"]
        if t == "string" and not isinstance(inst, str):
            errs.append({"instance_path": ipath, "schema_path": spath + ["type"]})
        elif t == "boolean" and not isinstance(inst, bool):
            errs.append({"instance_path": ipath, "schema_path": spath + ["type"]})
        elif t in ("int8", "uint8", "int16", "uint16", "int32", "uint32") and not isinstance(inst, int):
            errs.append({"instance_path": ipath, "schema_path": spath + ["type"]})
        elif t in ("float32", "float64") and not isinstance(inst, (int, float)):
            errs.append({"instance_path": ipath, "schema_path": spath + ["type"]})
    elif "properties" in schema:
        if not isinstance(inst, dict):
            errs.append({"instance_path": ipath, "schema_path": spath + ["properties"]})
            return
        for k, sub in schema["properties"].items():
            if k not in inst:
                errs.append({"instance_path": ipath, "schema_path": spath + ["properties", k]})
            else:
                _val(sub, inst[k], ipath + [k], spath + ["properties", k], errs)


def validate_instance(schema, instance):
    sc = check_schema(schema)
    if not sc["ok"]:
        return {"op": "validate", "ok": False, "error_code": "INVALID_SCHEMA", "valid_instance": None, "errors": None}
    errs = []
    _val(schema, instance, [], [], errs)
    errs.sort(key=lambda e: (e["instance_path"], e["schema_path"]))
    return {"op": "validate", "ok": True, "error_code": None, "valid_instance": len(errs) == 0, "errors": errs}


def run_scenario(operations):
    out = []
    for item in operations:
        if item["op"] == "check_schema":
            out.append(check_schema(item["schema"]))
        else:
            out.append(validate_instance(item["schema"], item["instance"]))
    return out
