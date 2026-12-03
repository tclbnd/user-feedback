"""Basic multipart header and Content-Disposition parser."""


class MultipartError(ValueError):
    """Error raised during multipart parsing."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def extract_boundary(content_type):
    if not content_type or "boundary=" not in content_type:
        raise MultipartError("INVALID_BOUNDARY", "missing boundary")
    raw = content_type.split("boundary=", 1)[1].split(";", 1)[0].strip()
    if not raw:
        raise MultipartError("INVALID_BOUNDARY", "empty boundary")
    return raw


def parse_part_headers(header_bytes):
    headers = {}
    for line in header_bytes.decode("latin-1").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = [v.strip()]
    return headers


def decode_ext_value(raw_ext):
    return raw_ext


def validate_filename(filename, policy="reject"):
    return filename


def parse_content_disposition(raw_cd, filename_policy="reject"):
    name, filename, src = "", None, None
    for piece in raw_cd.split(";")[1:]:
        if "=" not in piece:
            continue
        k, v = piece.split("=", 1)
        k = k.strip().lower()
        v = v.strip().strip('"')
        if k == "name":
            name = v
        elif k == "filename":
            filename, src = v, "filename"
    return {"name": name, "filename": filename, "filename_source": src}
