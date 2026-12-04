"""Basic robots.txt line parser prototype."""


class RobotsError(ValueError):
    """Raised when an input case, robots_txt, user_agent, or target is invalid."""


def parse_robots(text):
    if not isinstance(text, str):
        raise RobotsError("robots_txt must be a string")
    groups = []
    sitemaps = []
    current = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        field, val = line.split(":", 1)
        key = field.strip().lower()
        v = val.strip()
        if key == "user-agent":
            current = {"user_agents": [v.lower()], "rules": []}
            groups.append(current)
        elif key in ("allow", "disallow") and current is not None:
            current["rules"].append({"directive": key, "pattern": v, "raw": v})
        elif key == "sitemap" and v:
            sitemaps.append(v)
    return {"groups": groups, "sitemaps": sitemaps}
