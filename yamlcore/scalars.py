"""Basic YAML scalar parser prototype."""


class YamlSchemaError(ValueError):
    """Raised on invalid input case schema."""


class YamlParseError(ValueError):
    """Raised on YAML syntax or semantic errors."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def parse_plain_scalar(text):
    s = text.strip()
    if s in ("", "null", "~"):
        return None
    if s.lower() in ("true", "yes", "on"):
        return True
    if s.lower() in ("false", "no", "off"):
        return False
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s
