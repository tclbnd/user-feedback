"""Replay the original gateway schema for small scalar records."""
TYPES = {"i32": 5, "string": 8}


def varint(number):
    result = bytearray()
    while number > 127:
        result.append((number & 127) | 128)
        number >>= 7
    result.append(number)
    return result


def write(fields, value):
    output = bytearray()
    previous = 0
    for field in fields:
        name, kind, fid = field["name"], field["type"], field["id"]
        if name not in value:
            continue
        output.append(((fid - previous) << 4) | TYPES[kind])
        previous = fid
        item = value[name]
        if kind == "string":
            data = item.encode("utf-8")
            output.extend(varint(len(data)))
            output.extend(data)
        else:
            output.extend(varint((item << 1) ^ (item >> 31)))
    return (output + b"\0").hex()


def read(fields, data):
    stream = iter(data)

    def number():
        value, shift = 0, 0
        while True:
            byte = next(stream)
            value |= (byte & 127) << shift
            if byte < 128:
                return value
            shift += 7

    fields = {field["id"]: field for field in fields}
    result, fid = {}, 0
    for header in stream:
        if not header:
            break
        fid += header >> 4
        field = fields[fid]
        size = number()
        if field["type"] == "string":
            result[field["name"]] = bytes(next(stream) for _ in range(size)).decode("utf-8")
        else:
            result[field["name"]] = (size >> 1) ^ -(size & 1)
    return result


def replay(fixture):
    try:
        operation = fixture["op"]
        if operation == "encode":
            return {"hex": write(fixture["schema"], fixture["value"]), "error": None}
        if operation not in ("decode", "compat_decode"):
            return {"error": "INVALID_FIXTURE"}
        schema = fixture["reader_schema" if operation == "compat_decode" else "schema"]
        return {"value": read(schema, bytes.fromhex(fixture["hex"])), "error": None}
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration, RuntimeError):
        return {"error": "INVALID_FIXTURE"}
