"""Basic URI and JSON Pointer helpers."""
from urllib.parse import urljoin


def resolve_uri_reference(ref, base_uri=None):
    if not isinstance(ref, str) or not ref:
        raise ValueError("URI must be a non-empty string")
    if base_uri and "://" not in ref and not ref.startswith("about:") and not ref.startswith("urn:"):
        return urljoin(base_uri, ref)
    return ref


def validate_json_pointer(pointer):
    if not isinstance(pointer, str):
        raise ValueError("pointer must be a string")
    if pointer != "" and not pointer.startswith("/"):
        raise ValueError("pointer must start with /")
    return pointer
