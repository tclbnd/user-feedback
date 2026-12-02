"""JSON Schema Draft 2020-12 validator."""
from .validator import SchemaError, evaluate_case, validate_instance

__all__ = ["SchemaError", "evaluate_case", "validate_instance"]
