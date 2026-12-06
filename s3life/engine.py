"""Apply bucket lifecycle rules to object versions and multipart uploads."""

# Storage classes ordered from most to least expensive; transitions may only
# move towards a cheaper (later) class.
CLASS_ORDER = [
    "STANDARD",
    "INTELLIGENT_TIERING",
    "STANDARD_IA",
    "ONEZONE_IA",
    "GLACIER_IR",
    "GLACIER",
    "DEEP_ARCHIVE",
]

# Minimum days an object must stay in its current storage class before it may
# transition out of it; classes not listed require no minimum stay.
MIN_STAY = {
    "STANDARD_IA": 30,
    "ONEZONE_IA": 30,
    "GLACIER_IR": 90,
    "GLACIER": 90,
    "DEEP_ARCHIVE": 180,
}

# Objects smaller than this many bytes are never transitioned.
MIN_TRANSITION_SIZE = 131072


class LifecycleError(ValueError):
    """Invalid input document."""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def matches(rule, obj, prefix_only=False):
    """Whether a rule's filter selects the given object, version or upload.

    Delete markers are filtered as size 0 with no tags; uploads match on
    Prefix only. Tag filters require every listed tag, and the size bounds
    are exclusive, mirroring the S3 API.
    """
    flt = rule.get("Filter") or {}
    if not obj["Key"].startswith(flt.get("Prefix", "")):
        return False
    if prefix_only:
        return True
    if obj.get("DeleteMarker"):
        tags, size = {}, 0
    else:
        tags, size = obj.get("Tags") or {}, obj.get("Size", 0)
    want = flt.get("Tags") or []
    if any(tags.get(t["Key"]) != t["Value"] for t in want):
        return False
    if "ObjectSizeGreaterThan" in flt and size <= flt["ObjectSizeGreaterThan"]:
        return False
    if "ObjectSizeLessThan" in flt and size >= flt["ObjectSizeLessThan"]:
        return False
    return True


def check(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise LifecycleError("expected a named case")
    if not _is_int(doc.get("eval_day")) or doc["eval_day"] < 0:
        raise LifecycleError("eval_day must be a non-negative integer")
    rules = doc.get("rules")
    if not isinstance(rules, list) or not rules:
        raise LifecycleError("rules must be a non-empty list")
    seen_ids = set()
    for rule in rules:
        rid = rule.get("ID")
        if not rid:
            raise LifecycleError("rule ID is required")
        if rid in seen_ids:
            raise LifecycleError("rule IDs must be unique")
        seen_ids.add(rid)
        exp = rule.get("Expiration") or {}
        keys = sum(1 for k in ("Days", "Date", "ExpiredObjectDeleteMarker") if k in exp)
        if keys > 1:
            raise LifecycleError(
                "Expiration allows only one of Days, Date or ExpiredObjectDeleteMarker")
        nve = rule.get("NoncurrentVersionExpiration")
        if nve is not None and not _is_int(nve.get("NoncurrentDays")):
            raise LifecycleError("NoncurrentVersionExpiration requires NoncurrentDays")
        for t in rule.get("Transitions") or []:
            if t.get("StorageClass") not in CLASS_ORDER:
                raise LifecycleError("unknown transition storage class")
            if ("Days" in t) == ("Date" in t):
                raise LifecycleError("transition requires exactly one of Days or Date")
    objects = doc.get("objects", [])
    created_per_key = {}
    for obj in objects:
        if not obj.get("Key") or not obj.get("VersionId"):
            raise LifecycleError("Key and VersionId are required")
        if not _is_int(obj.get("Created")):
            raise LifecycleError("Created must be an integer day")
        if obj.get("StorageClass", "STANDARD") not in CLASS_ORDER:
            raise LifecycleError("unknown storage class")
        seen = created_per_key.setdefault(obj["Key"], set())
        if obj["Created"] in seen:
            raise LifecycleError("Created must differ across versions of a Key")
        seen.add(obj["Created"])
    for up in doc.get("uploads", []):
        if not up.get("Key") or not up.get("UploadId") or not _is_int(up.get("Initiated")):
            raise LifecycleError("uploads require Key, UploadId and Initiated")
    return doc["name"], doc["eval_day"], doc.get("versioned", True), rules


def _due_day(start, action):
    """Day on which a Days/Date style action becomes effective."""
    if "Days" in action:
        return start + action["Days"]
    return action["Date"]


def _candidates(rules, obj, day, versioned, current, newer_created, newer_noncurrent, expired_marker):
    """All actions due for a version as (action, target, due_day, rule_id)."""
    out = []
    for rule in rules:
        if rule.get("Status", "Enabled") != "Enabled":
            continue
        if not matches(rule, obj):
            continue
        rid = rule["ID"]
        if obj.get("DeleteMarker"):
            exp = rule.get("Expiration") or {}
            if current and expired_marker and exp.get("ExpiredObjectDeleteMarker") is True:
                out.append(("delete", None, day, rid))
            continue
        if not current:
            nve = rule.get("NoncurrentVersionExpiration")
            if nve and newer_noncurrent >= nve.get("NewerNoncurrentVersions", 0):
                due = newer_created + nve["NoncurrentDays"]
                if day >= due:
                    out.append(("delete", None, due, rid))
            continue
        exp = rule.get("Expiration") or {}
        if "Days" in exp or "Date" in exp:
            due = _due_day(obj["Created"], exp)
            if day >= due:
                out.append(("add_marker" if versioned else "delete", None, due, rid))
        cls = obj.get("StorageClass", "STANDARD")
        since = obj.get("ClassSince", obj["Created"])
        for t in rule.get("Transitions") or []:
            due = _due_day(obj["Created"], t)
            if day < due:
                continue
            if CLASS_ORDER.index(t["StorageClass"]) <= CLASS_ORDER.index(cls):
                continue
            if obj.get("Size", 0) < MIN_TRANSITION_SIZE:
                continue
            if day - since < MIN_STAY.get(cls, 0):
                continue
            out.append(("transition", t["StorageClass"], due, rid))
    return out


def _pick(cands):
    """Earliest effective day wins; ties go to the lexicographically smallest ID."""
    return min(cands, key=lambda c: (c[2], c[3]))


def decide(rules, obj, day, versioned, current, newer_created=None,
           newer_noncurrent=0, expired_marker=False):
    """Resolve all due actions for one version into a single outcome.

    S3 conflict rules: permanent deletion beats transition, and transition
    beats the creation of a delete marker. Among transitions the cheapest
    eligible target class wins.
    """
    cands = _candidates(rules, obj, day, versioned, current,
                        newer_created, newer_noncurrent, expired_marker)
    if not cands:
        return "none", None, None
    deletes = [c for c in cands if c[0] == "delete"]
    if deletes:
        return "delete", None, _pick(deletes)[3]
    transitions = [c for c in cands if c[0] == "transition"]
    if transitions:
        cheapest = max(CLASS_ORDER.index(c[1]) for c in transitions)
        best = _pick([c for c in transitions if CLASS_ORDER.index(c[1]) == cheapest])
        return "transition", best[1], best[3]
    best = _pick(cands)
    return best[0], None, best[3]


def evaluate_case(doc):
    name, day, versioned, rules = check(doc)
    groups = {}
    for obj in doc.get("objects", []):
        groups.setdefault(obj["Key"], []).append(obj)
    versions = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda o: o["Created"], reverse=True)
        for i, obj in enumerate(members):
            current = i == 0
            action, target, rule = decide(
                rules, obj, day, versioned, current,
                newer_created=members[i - 1]["Created"] if i else None,
                newer_noncurrent=i - 1 if i else 0,
                expired_marker=bool(obj.get("DeleteMarker")) and len(members) == 1,
            )
            versions.append({"key": key, "version_id": obj["VersionId"], "action": action,
                             "storage_class": target, "rule": rule})
    uploads = []
    for up in sorted(doc.get("uploads", []), key=lambda u: (u["Key"], u["UploadId"])):
        best = None
        for rule in rules:
            if rule.get("Status", "Enabled") != "Enabled":
                continue
            abort = rule.get("AbortIncompleteMultipartUpload")
            if abort and matches(rule, up, prefix_only=True):
                due = up["Initiated"] + abort["DaysAfterInitiation"]
                if day >= due and (best is None or (due, rule["ID"]) < best):
                    best = (due, rule["ID"])
        uploads.append({"key": up["Key"], "upload_id": up["UploadId"],
                        "action": "abort" if best else "none",
                        "rule": best[1] if best else None})
    counts = {"delete": 0, "add_marker": 0, "transition": 0, "abort": 0}
    for row in versions + uploads:
        if row["action"] in counts:
            counts[row["action"]] += 1
    return {"name": name, "valid": True, "error": None, "versions": versions, "uploads": uploads, "counts": counts}
