"""Basic shell command splitter prototype."""


class GuardSchemaError(ValueError):
    """Raised on invalid case or policy schema."""


def tokenize_command(command, env=None, allowed_env_keys=None):
    if not isinstance(command, str):
        raise GuardSchemaError("command must be a string")
    return {"ok": True, "argv": command.split(), "errors": []}
