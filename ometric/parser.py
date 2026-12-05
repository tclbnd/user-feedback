"""Basic OpenMetrics line splitter prototype."""


class MetricSchemaError(ValueError):
    """Raised on invalid case schema."""


class MetricParseError(ValueError):
    """Raised on OpenMetrics syntax or semantic error."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def split_samples(text):
    families = {}
    order = []
    for raw in text.splitlines():
        if not raw or raw.startswith("#"):
            if raw.startswith("# TYPE "):
                parts = raw.split()
                if len(parts) == 4:
                    fam = parts[2]
                    if fam not in families:
                        families[fam] = {"name": fam, "type": parts[3], "help": "", "unit": "", "samples": []}
                        order.append(fam)
                    else:
                        families[fam]["type"] = parts[3]
            elif raw.startswith("# HELP "):
                parts = raw.split(" ", 3)
                if len(parts) == 4:
                    fam = parts[2]
                    if fam not in families:
                        families[fam] = {"name": fam, "type": "unknown", "help": parts[3], "unit": "", "samples": []}
                        order.append(fam)
                    else:
                        families[fam]["help"] = parts[3]
            continue
        parts = raw.split()
        if len(parts) >= 2:
            mname = parts[0].split("{", 1)[0]
            val = float(parts[1])
            fam = mname[:-6] if mname.endswith("_total") and mname[:-6] in families else mname
            if fam not in families:
                families[fam] = {"name": fam, "type": "unknown", "help": "", "unit": "", "samples": []}
                order.append(fam)
            families[fam]["samples"].append({"name": mname, "labels": {}, "value": val, "timestamp": None})
    return [families[k] for k in order]
