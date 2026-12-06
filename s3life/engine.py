"""Apply bucket lifecycle rules to object versions and multipart uploads."""


class LifecycleError(ValueError):
    """Invalid input document."""


def matches(rule, obj):
    flt = rule.get("Filter") or {}
    if not obj["Key"].startswith(flt.get("Prefix", "")):
        return False
    tags = flt.get("Tags") or []
    if tags and not any(obj.get("Tags", {}).get(t["Key"]) == t["Value"] for t in tags):
        return False
    size = obj.get("Size", 0)
    if "ObjectSizeGreaterThan" in flt and size < flt["ObjectSizeGreaterThan"]:
        return False
    if "ObjectSizeLessThan" in flt and size > flt["ObjectSizeLessThan"]:
        return False
    return True


def check(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise LifecycleError("expected a named case")
    if not isinstance(doc.get("eval_day"), int):
        raise LifecycleError("eval_day must be an integer")
    rules = doc.get("rules")
    if not isinstance(rules, list) or not rules:
        raise LifecycleError("rules must be a non-empty list")
    for rule in rules:
        if not rule.get("ID"):
            raise LifecycleError("rule ID is required")
    for obj in doc.get("objects", []):
        if not obj.get("Key") or not obj.get("VersionId"):
            raise LifecycleError("Key and VersionId are required")
    return doc["name"], doc["eval_day"], doc.get("versioned", True), rules


def decide(rules, obj, day, versioned, current):
    age = day - obj["Created"]
    for rule in rules:
        if not matches(rule, obj):
            continue
        if obj.get("DeleteMarker"):
            if current and (rule.get("Expiration") or {}).get("ExpiredObjectDeleteMarker"):
                return "delete", None, rule["ID"]
            continue
        if not current:
            nve = rule.get("NoncurrentVersionExpiration")
            if nve and age >= nve["NoncurrentDays"]:
                return "delete", None, rule["ID"]
            continue
        exp = rule.get("Expiration") or {}
        if exp.get("Days") and age >= exp["Days"]:
            return ("add_marker" if versioned else "delete"), None, rule["ID"]
        for t in rule.get("Transitions") or []:
            if age >= t["Days"]:
                return "transition", t["StorageClass"], rule["ID"]
    return "none", None, None


def evaluate_case(doc):
    name, day, versioned, rules = check(doc)
    groups = {}
    for obj in doc.get("objects", []):
        groups.setdefault(obj["Key"], []).append(obj)
    versions = []
    for key in sorted(groups):
        for i, obj in enumerate(groups[key]):
            action, target, rule = decide(rules, obj, day, versioned, i == 0)
            versions.append({"key": key, "version_id": obj["VersionId"], "action": action,
                             "storage_class": target, "rule": rule})
    uploads = []
    for up in doc.get("uploads", []):
        hit = None
        for rule in rules:
            abort = rule.get("AbortIncompleteMultipartUpload")
            if abort and matches(rule, up) and day - up["Initiated"] > abort["DaysAfterInitiation"]:
                hit = rule["ID"]
                break
        uploads.append({"key": up["Key"], "upload_id": up["UploadId"], "action": "abort" if hit else "none",
                        "rule": hit})
    counts = {"delete": 0, "add_marker": 0, "transition": 0, "abort": 0}
    for row in versions + uploads:
        if row["action"] in counts:
            counts[row["action"]] += 1
    return {"name": name, "valid": True, "error": None, "versions": versions, "uploads": uploads, "counts": counts}
