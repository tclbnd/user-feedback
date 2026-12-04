"""smtpenv: RFC 5321 SMTP envelope and session state machine."""
from .paths import SmtpSchemaError, parse_path
from .session import run_session, evaluate_case

__all__ = ["SmtpSchemaError", "parse_path", "run_session", "evaluate_case"]
