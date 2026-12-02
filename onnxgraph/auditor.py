"""ONNX Protobuf wire-format parser and graph topology / weight auditor.

Zero-dependency decoder for the subset of ``onnx/onnx.proto3`` used by
the deployment pre-flight checks.  Root causes addressed here:

* empty-string node inputs/outputs are the ONNX convention for an
  omitted optional value and must not be reported as undefined
  references (``""`` is also excluded from SSA duplicate checks);
* TensorProto numeric storage is decoded from ``raw_data`` *and* from
  the packed / unpacked typed fields (``float_data``, ``int32_data``,
  ``int64_data``, ``double_data``, ``uint64_data``) across the full
  numeric ``DataType`` table -- including FLOAT16, BFLOAT16 and the
  UINT8/INT8/BOOL integer specifications;
* the graph is checked for static dependency cycles, duplicate node /
  graph outputs (SSA uniqueness) and duplicate initializer names;
* ``ir_version`` and every ``opset_import`` version are validated;
* external weights (``data_location == EXTERNAL``) are audited for
  path traversal / directory containment relative to the model
  directory and for offset/length byte bounds against the backing
  blob.  Both the spec ``external_data`` (TensorProto field 16,
  ``ExternalData`` messages) and the key/value external-metadata
  encoding used by ``fixtures/audit_ext_opt.onnx`` (repeated field 13
  ``{string key = 1, string value = 2}`` messages) are understood.

Malformed wire data raises :class:`OnnxError`; semantic audit
violations are collected as ``issues`` and surface with
``valid: false`` and ``error: null``.
"""

import hashlib
import math
from pathlib import Path

# ---------------------------------------------------------------------------
# TensorProto.DataType (onnx/onnx.proto3)
# code -> (canonical type name, bytes per element of canonical LE bytes)
# ``None`` marks variable-length storage (STRING).
# ---------------------------------------------------------------------------
DTYPE_INFO = {
    1: ("FLOAT", 4),
    2: ("UINT8", 1),
    3: ("INT8", 1),
    4: ("UINT16", 2),
    5: ("INT16", 2),
    6: ("INT32", 4),
    7: ("INT64", 8),
    8: ("STRING", None),
    9: ("BOOL", 1),
    10: ("FLOAT16", 2),
    11: ("DOUBLE", 8),
    12: ("UINT32", 4),
    13: ("UINT64", 8),
    14: ("COMPLEX64", 8),
    15: ("COMPLEX128", 16),
    16: ("BFLOAT16", 2),
    17: ("FLOAT8E4M3FN", 1),
    18: ("FLOAT8E4M3FNUZ", 1),
    19: ("FLOAT8E5M2", 1),
}

# Version windows accepted by this auditor.  The shipped fixtures exercise
# ir_version 8/9 and standard opset 17/19; the ceilings leave headroom for
# newer releases while rejecting structurally illegal sentinels such as
# 0 (missing/default) and 999/9999.
MIN_IR_VERSION = 1
MAX_IR_VERSION = 16
MIN_OPSET_VERSION = 1
MAX_OPSET_VERSION = 32

# TensorProto field numbers per onnx.proto3.
TENSOR_FIELD_DIMS = 1
TENSOR_FIELD_DATA_TYPE = 2
TENSOR_FIELD_FLOAT_DATA = 4
TENSOR_FIELD_INT32_DATA = 5
TENSOR_FIELD_STRING_DATA = 6
TENSOR_FIELD_INT64_DATA = 7
TENSOR_FIELD_NAME = 8
TENSOR_FIELD_RAW_DATA = 9
TENSOR_FIELD_DOUBLE_DATA = 10
TENSOR_FIELD_UINT64_DATA = 11
TENSOR_FIELD_DOC_STRING = 12
TENSOR_FIELD_DATA_LOCATION = 14
TENSOR_FIELD_EXTERNAL_DATA = 16
# Non-standard-but-shipped key/value external metadata encoding.
TENSOR_FIELD_EXT_KV = 13

DATA_LOCATION_DEFAULT = 0
DATA_LOCATION_EXTERNAL = 1

# Accepted key names in the field-13 key/value external encoding.
_EXT_KV_KEY_ALIASES = {
    "location": "location", "path": "location", "file": "location",
    "filename": "location", "file_name": "location", "uri": "location",
    "offset": "offset", "start": "offset", "begin": "offset",
    "length": "length", "size": "length", "bytes": "length",
    "checksum": "checksum", "sha256": "checksum", "digest": "checksum",
}


class OnnxError(ValueError):
    """Raised on malformed Protobuf wire format."""


# --------------------------- protobuf wire layer --------------------------

def _varint(buf, pos, end):
    """Decode one unsigned base-128 varint; return ``(value, new_pos)``."""
    val = shift = 0
    for _ in range(10):
        if pos >= end:
            raise OnnxError("Truncated varint in protobuf stream")
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise OnnxError("Varint exceeds 10 bytes")


def _fields(buf):
    """Yield ``(field_number, wire_type, value)`` for every field in *buf*.

    Wire type 0 yields an ``int``; wire types 1/5/2 yield ``bytes``
    (fixed64 / fixed32 / length-delimited payload respectively).
    """
    pos, end = 0, len(buf)
    while pos < end:
        tag, pos = _varint(buf, pos, end)
        fno, wt = tag >> 3, tag & 7
        if fno == 0:
            raise OnnxError("Invalid protobuf field number 0")
        if wt == 0:
            val, pos = _varint(buf, pos, end)
        elif wt == 1:
            if pos + 8 > end:
                raise OnnxError("Truncated 64-bit fixed field")
            val, pos = bytes(buf[pos:pos + 8]), pos + 8
        elif wt == 2:
            ln, pos = _varint(buf, pos, end)
            if pos + ln > end:
                raise OnnxError("Truncated length-delimited field")
            val, pos = bytes(buf[pos:pos + ln]), pos + ln
        elif wt == 5:
            if pos + 4 > end:
                raise OnnxError("Truncated 32-bit fixed field")
            val, pos = bytes(buf[pos:pos + 4]), pos + 4
        else:
            raise OnnxError(f"Unsupported protobuf wire type {wt}")
        yield fno, wt, val


def _unpack_varints(payload):
    """Decode a packed repeated-varint payload into a list of integers."""
    values = []
    pos, end = 0, len(payload)
    while pos < end:
        val, pos = _varint(payload, pos, end)
        values.append(val)
    return values


# --------------------------- tensor decoding ------------------------------

def _coerce_meta_number(value):
    """Coerce an external offset/length value (int or decimal string) to int."""
    if isinstance(value, int):
        return value
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", "replace").strip()
    else:
        text = str(value).strip()
    try:
        return int(text, 10)
    except (TypeError, ValueError):
        return None


def _empty_external_desc():
    return {"location": None, "offset": None, "length": None, "checksum": None}


def _parse_external_descriptor(raw):
    """Parse one external-data message.

    Supports the spec ``ExternalData`` layout
    (``location = 1`` string, ``offset = 2`` uint64 varint,
    ``length = 3`` uint64 varint, ``checksum = 4`` string) -- including
    offset/length encoded as decimal strings -- and the fixture's
    key/value form where field 1 carries the literal metadata key and
    field 2/3 carries the value.
    """
    fields = list(_fields(raw))

    first_key = None
    for fno, wt, val in fields:
        if fno == 1 and wt == 2:
            first_key = bytes(val).decode("utf-8", "replace").strip().lower()
            break

    # Key/value pair message (the audit_ext_opt.onnx encoding).
    if first_key in _EXT_KV_KEY_ALIASES:
        desc = _empty_external_desc()
        current_key = _EXT_KV_KEY_ALIASES[first_key]
        for fno, wt, val in fields:
            if fno == 1 and wt == 2:
                key_text = bytes(val).decode("utf-8", "replace").strip().lower()
                current_key = _EXT_KV_KEY_ALIASES.get(key_text, current_key)
            elif fno in (2, 3):
                if wt == 0:
                    desc[current_key] = val if current_key in ("offset", "length") else str(val)
                elif wt == 2:
                    if current_key in ("offset", "length"):
                        desc[current_key] = _coerce_meta_number(val)
                    else:
                        desc[current_key] = bytes(val).decode("utf-8", "replace")
        return desc

    # Spec ExternalData message.
    desc = _empty_external_desc()
    for fno, wt, val in fields:
        if fno == 1 and wt == 2:
            desc["location"] = bytes(val).decode("utf-8", "replace")
        elif fno == 2:
            desc["offset"] = val if wt == 0 else _coerce_meta_number(val)
        elif fno == 3:
            desc["length"] = val if wt == 0 else _coerce_meta_number(val)
        elif fno == 4 and wt == 2:
            desc["checksum"] = bytes(val).decode("utf-8", "replace")
    return desc


def _merge_external(descriptors):
    """Merge several partial external descriptors of one tensor."""
    merged = _empty_external_desc()
    for desc in descriptors:
        for key in merged:
            if merged[key] is None and desc.get(key) is not None:
                merged[key] = desc[key]
    return merged


def _parse_tensor(raw):
    """Decode a TensorProto message into a normalized dictionary."""
    t = {
        "dims": [], "data_type": 0, "name": "", "doc_string": "",
        "data_location": DATA_LOCATION_DEFAULT,
        "raw_data": None,
        "float_data": [],      # each entry is one 4-byte LE float chunk
        "double_data": [],     # each entry is one 8-byte LE double chunk
        "int32_data": [],      # decoded varint values (32-bit patterns)
        "int64_data": [],      # decoded varint values (64-bit patterns)
        "uint64_data": [],     # decoded varint values
        "string_data": [],     # raw bytes of each string element
        "external": [],        # parsed external descriptors
    }
    for fno, wt, val in _fields(raw):
        if fno == TENSOR_FIELD_DIMS:
            # dims is repeated int64: either unpacked varint fields or one
            # packed length-delimited varint blob.
            if wt == 0:
                t["dims"].append(val)
            elif wt == 2:
                t["dims"].extend(_unpack_varints(val))
        elif fno == TENSOR_FIELD_DATA_TYPE and wt == 0:
            t["data_type"] = val
        elif fno == TENSOR_FIELD_NAME and wt == 2:
            t["name"] = bytes(val).decode("utf-8")
        elif fno == TENSOR_FIELD_DOC_STRING and wt == 2:
            t["doc_string"] = bytes(val).decode("utf-8", "replace")
        elif fno == TENSOR_FIELD_RAW_DATA and wt == 2:
            t["raw_data"] = bytes(val)
        elif fno == TENSOR_FIELD_FLOAT_DATA:
            if wt == 5:  # unpacked fixed32 element
                t["float_data"].append(bytes(val))
            elif wt == 2:  # packed concatenation of fixed32 values
                if len(val) % 4 != 0:
                    raise OnnxError("Packed float_data length is not a multiple of 4")
                for pos in range(0, len(val), 4):
                    t["float_data"].append(bytes(val[pos:pos + 4]))
        elif fno == TENSOR_FIELD_DOUBLE_DATA:
            if wt == 1:  # unpacked fixed64 element
                t["double_data"].append(bytes(val))
            elif wt == 2:  # packed concatenation of fixed64 values
                if len(val) % 8 != 0:
                    raise OnnxError("Packed double_data length is not a multiple of 8")
                for pos in range(0, len(val), 8):
                    t["double_data"].append(bytes(val[pos:pos + 8]))
        elif fno == TENSOR_FIELD_INT32_DATA:
            if wt == 0:  # unpacked varint element
                t["int32_data"].append(val)
            elif wt == 2:  # packed varint blob
                t["int32_data"].extend(_unpack_varints(val))
        elif fno == TENSOR_FIELD_INT64_DATA:
            if wt == 0:
                t["int64_data"].append(val)
            elif wt == 2:
                t["int64_data"].extend(_unpack_varints(val))
        elif fno == TENSOR_FIELD_UINT64_DATA:
            if wt == 0:
                t["uint64_data"].append(val)
            elif wt == 2:
                t["uint64_data"].extend(_unpack_varints(val))
        elif fno == TENSOR_FIELD_STRING_DATA and wt == 2:
            t["string_data"].append(bytes(val))
        elif fno == TENSOR_FIELD_DATA_LOCATION and wt == 0:
            t["data_location"] = val
        elif fno == TENSOR_FIELD_EXTERNAL_DATA and wt == 2:
            t["external"].append(_parse_external_descriptor(val))
        elif fno == TENSOR_FIELD_EXT_KV and wt == 2:
            t["external"].append(_parse_external_descriptor(val))
    return t


def _element_count(dims):
    """Number of tensor elements from its shape (empty shape == scalar 1)."""
    return math.prod(dims) if dims else 1


def _extract_canonical_bytes(t, itemsize):
    """Return ``(canonical_little_endian_bytes, storage_label)``.

    Typed varint fields are narrowed to the dtype's element width so that
    e.g. BFLOAT16 patterns carried in ``int32_data`` become their canonical
    2-byte LE representation.  Returns ``(None, label)`` when the tensor
    carries no inline payload.
    """
    if t["raw_data"] is not None:
        return t["raw_data"], "raw_data"
    if t["string_data"]:
        return b"".join(t["string_data"]), "string_data"
    if t["float_data"]:
        return b"".join(t["float_data"]), "float_data"
    if t["double_data"]:
        return b"".join(t["double_data"]), "double_data"
    if t["int32_data"]:
        width = itemsize if isinstance(itemsize, int) and 1 <= itemsize <= 4 else 4
        mask = (1 << (width * 8)) - 1
        return b"".join(
            (value & mask).to_bytes(width, byteorder="little")
            for value in t["int32_data"]
        ), "int32_data"
    if t["int64_data"]:
        width = itemsize if isinstance(itemsize, int) and 1 <= itemsize <= 8 else 8
        mask = (1 << (width * 8)) - 1
        return b"".join(
            (value & mask).to_bytes(width, byteorder="little")
            for value in t["int64_data"]
        ), "int64_data"
    if t["uint64_data"]:
        return b"".join(
            (value & 0xFFFFFFFFFFFFFFFF).to_bytes(8, byteorder="little")
            for value in t["uint64_data"]
        ), "uint64_data"
    return None, "raw_data"


# ------------------------- external weight audit --------------------------

def _safe_external_target(model_dir, location):
    """Validate *location* against the model directory.

    Returns ``(resolved_path, error)``; exactly one is non-None.  Both
    lexical ``..`` traversal and symlink/resolved-path escape are
    rejected, and absolute / drive-qualified / UNC paths are refused.
    """
    if not location:
        return None, "external weight has an empty location"
    normalized = location.replace("\\", "/")
    if normalized.startswith("/"):
        return None, f"absolute external path {location!r} is not allowed"
    if normalized.startswith("//"):
        return None, f"UNC external path {location!r} is not allowed"
    if len(normalized) >= 2 and normalized[1] == ":":
        return None, f"drive-qualified external path {location!r} is not allowed"
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    depth = 0
    for part in parts:
        if part == "..":
            depth -= 1
            if depth < 0:
                return None, f"external path {location!r} escapes the model directory via '..'"
        else:
            depth += 1
    candidate = model_dir.joinpath(*parts) if parts else model_dir
    try:
        resolved = candidate.resolve(strict=False)
        resolved.relative_to(model_dir.resolve())
    except OSError as exc:
        return None, f"external path {location!r} cannot be resolved: {exc}"
    except ValueError:
        return None, f"external path {location!r} resolves outside the model directory"
    return resolved, None


def _audit_external_tensor(model_path, tensor, meta, itemsize, element_count):
    """Audit one EXTERNAL tensor; return ``(report_entry, issues, sha)``."""
    model_dir = Path(model_path).resolve().parent
    name = tensor["name"]
    location = meta.get("location") or ""
    raw_offset = meta.get("offset")
    raw_length = meta.get("length")
    expected_bytes = element_count * itemsize if isinstance(itemsize, int) else 0
    # Protobuf scalar defaults: an omitted offset is 0; an omitted length is
    # normalized to the byte count implied by the tensor shape/dtype.
    offset = raw_offset if isinstance(raw_offset, int) else 0
    length = raw_length if isinstance(raw_length, int) else expected_bytes

    entry = {
        "name": name,
        "location": location,
        "offset": offset,
        "length": length,
        "expected_bytes": expected_bytes,
        "safe": False,
        "sha256_prefix": None,
    }
    issues = []

    target, path_error = _safe_external_target(model_dir, location)
    if path_error is not None:
        issues.append({
            "code": "EXTERNAL_DATA_UNSAFE",
            "message": f"Tensor {name!r}: {path_error}",
        })

    malformed_numbers = (
        (raw_offset is not None and not isinstance(raw_offset, int))
        or (raw_length is not None and not isinstance(raw_length, int))
    )
    if malformed_numbers:
        issues.append({
            "code": "EXTERNAL_DATA_BOUNDS",
            "message": (f"Tensor {name!r}: external offset/length must be integers "
                        f"(offset={raw_offset!r}, length={raw_length!r})"),
        })
    elif offset < 0 or length < 0:
        issues.append({
            "code": "EXTERNAL_DATA_BOUNDS",
            "message": f"Tensor {name!r}: negative external offset/length ({offset}, {length})",
        })
    elif target is not None:
        try:
            blob = target.read_bytes()
        except OSError as exc:
            issues.append({
                "code": "EXTERNAL_DATA_BOUNDS",
                "message": f"Tensor {name!r}: cannot read external weight {location!r}: {exc}",
            })
        else:
            file_size = len(blob)
            end = offset + length
            if offset > file_size or end > file_size:
                issues.append({
                    "code": "EXTERNAL_DATA_BOUNDS",
                    "message": (f"Tensor {name!r}: external byte range [{offset}, {end}) "
                                f"is outside {location!r} ({file_size} bytes)"),
                })
            elif length < expected_bytes:
                issues.append({
                    "code": "EXTERNAL_DATA_BOUNDS",
                    "message": (f"Tensor {name!r}: declared external length {length} is "
                                f"smaller than the tensor needs {expected_bytes} bytes"),
                })
            else:
                region = blob[offset:offset + expected_bytes]
                if len(region) != expected_bytes:
                    issues.append({
                        "code": "EXTERNAL_DATA_BOUNDS",
                        "message": (f"Tensor {name!r}: external region at offset {offset} "
                                    f"has only {len(region)} bytes, expected {expected_bytes}"),
                    })
                else:
                    entry["sha256_prefix"] = hashlib.sha256(region).hexdigest()[:16]

    entry["safe"] = not issues
    return entry, issues, entry["sha256_prefix"]


# ----------------------------- graph topology -----------------------------

def _node_label(node, index):
    label = f"node #{index}"
    if node.get("op_type"):
        label = f"{node['op_type']} #{index}"
    if node.get("name"):
        label += f" ({node['name']!r})"
    return label


def _find_graph_cycle(nodes, producer):
    """Return a human-readable cycle description, or ``None`` for a DAG.

    ``producer`` maps a tensor name to the index of the node that emits
    it.  Dependency edges run producer-node -> consumer-node; an empty
    input string has no tensor name and therefore no edge.  An iterative
    DFS keeps this safe for large graphs.
    """
    count = len(nodes)
    if count == 0:
        return None
    adjacency = [[] for _ in range(count)]
    for consumer, node in enumerate(nodes):
        for tensor_name in node["inputs"]:
            if not tensor_name:
                continue
            producer_node = producer.get(tensor_name)
            if producer_node is not None:
                adjacency[producer_node].append(consumer)

    color = [0] * count  # 0=unvisited, 1=on current DFS path, 2=done
    for start in range(count):
        if color[start] != 0:
            continue
        color[start] = 1
        path = [start]
        stack = [(start, 0)]  # (node index, next adjacency position)
        while stack:
            u, next_edge = stack[-1]
            if next_edge < len(adjacency[u]):
                v = adjacency[u][next_edge]
                stack[-1] = (u, next_edge + 1)
                if color[v] == 0:
                    color[v] = 1
                    path.append(v)
                    stack.append((v, 0))
                elif color[v] == 1:
                    cycle_nodes = path[path.index(v):] + [v]
                    return " -> ".join(_node_label(nodes[i], i) for i in cycle_nodes)
            else:
                color[u] = 2
                stack.pop()
                path.pop()
    return None


def _parse_node(raw):
    """Decode a NodeProto message (input/output are repeated strings)."""
    node = {"inputs": [], "outputs": [], "name": "", "op_type": "", "domain": ""}
    for fno, wt, val in _fields(raw):
        if fno == 1 and wt == 2:  # NodeProto.input
            node["inputs"].append(bytes(val).decode("utf-8"))
        elif fno == 2 and wt == 2:  # NodeProto.output
            node["outputs"].append(bytes(val).decode("utf-8"))
        elif fno == 3 and wt == 2:  # NodeProto.name
            node["name"] = bytes(val).decode("utf-8")
        elif fno == 4 and wt == 2:  # NodeProto.op_type
            node["op_type"] = bytes(val).decode("utf-8")
        elif fno == 6 and wt == 2:  # NodeProto.domain
            node["domain"] = bytes(val).decode("utf-8")
    return node


def _value_info_name(raw):
    """Return the name (field 1) of a ValueInfoProto message."""
    for fno, wt, val in _fields(raw):
        if fno == 1 and wt == 2:
            return bytes(val).decode("utf-8")
    return ""


def _parse_model(raw):
    """Decode a ModelProto message into a normalized dictionary."""
    model = {
        "ir_version": 0,
        "producer_name": "",
        "opset_imports": [],
        "graph": None,
    }
    for fno, wt, val in _fields(raw):
        if fno == 1 and wt == 0:  # ModelProto.ir_version
            model["ir_version"] = val
        elif fno == 2 and wt == 2:  # ModelProto.producer_name
            model["producer_name"] = bytes(val).decode("utf-8")
        elif fno == 8 and wt == 2:  # ModelProto.opset_import (OperatorSetIdProto)
            domain, version = "", 0
            for sf, sw, sv in _fields(val):
                if sf == 1 and sw == 2:  # OperatorSetIdProto.domain
                    domain = bytes(sv).decode("utf-8")
                elif sf == 2 and sw == 0:  # OperatorSetIdProto.version
                    version = sv
            model["opset_imports"].append({"domain": domain, "version": version})
        elif fno == 7 and wt == 2:  # ModelProto.graph (GraphProto)
            graph = {"name": "", "nodes": [], "initializers": [],
                     "inputs": [], "outputs": []}
            for gf, gw, gv in _fields(val):
                if gf == 1 and gw == 2:  # GraphProto.node
                    graph["nodes"].append(_parse_node(gv))
                elif gf == 2 and gw == 2:  # GraphProto.name
                    graph["name"] = bytes(gv).decode("utf-8")
                elif gf == 5 and gw == 2:  # GraphProto.initializer
                    graph["initializers"].append(_parse_tensor(gv))
                elif gf == 11 and gw == 2:  # GraphProto.input (ValueInfoProto)
                    graph["inputs"].append(_value_info_name(gv))
                elif gf == 12 and gw == 2:  # GraphProto.output (ValueInfoProto)
                    graph["outputs"].append(_value_info_name(gv))
            model["graph"] = graph
    if model["graph"] is None:
        raise OnnxError("ModelProto missing required graph field")
    return model


def audit_model(path):
    """Parse and audit the ONNX model at *path*.

    Returns the report dictionary described in ``README.md``.  Malformed
    wire data raises :class:`OnnxError` (or another decode error); every
    semantic violation is accumulated in ``issues`` so a single run
    reports all problems.
    """
    model = _parse_model(Path(path).read_bytes())
    graph = model["graph"]
    issues = []
    initializer_reports = []
    external_reports = []

    # ---- IR / opset version validation ------------------------------------
    ir_version = model["ir_version"]
    if not isinstance(ir_version, int) or not (MIN_IR_VERSION <= ir_version <= MAX_IR_VERSION):
        issues.append({
            "code": "INVALID_IR_VERSION",
            "message": (f"ir_version {ir_version!r} is not a supported ONNX IR version "
                        f"(accepted range {MIN_IR_VERSION}..{MAX_IR_VERSION})"),
        })
    if not model["opset_imports"]:
        issues.append({
            "code": "INVALID_OPSET",
            "message": "ModelProto declares no opset_import; every ONNX model must import an operator set",
        })
    for opset in model["opset_imports"]:
        version = opset["version"]
        domain = opset["domain"]
        if not isinstance(version, int) or not (MIN_OPSET_VERSION <= version <= MAX_OPSET_VERSION):
            issues.append({
                "code": "INVALID_OPSET",
                "message": (f"Illegal operator set import domain={domain!r} version={version!r}: "
                            f"version must be in [{MIN_OPSET_VERSION}, {MAX_OPSET_VERSION}]"),
            })

    # ---- Initializers / tensor storage ------------------------------------
    initializer_index = {}
    for index, tensor in enumerate(graph["initializers"]):
        name = tensor["name"]
        if name in initializer_index:
            issues.append({
                "code": "DUPLICATE_INITIALIZER",
                "message": (f"Initializer weight {name!r} is declared multiple times "
                            f"(graph.initializer indices {initializer_index[name]} and {index})"),
            })
        else:
            initializer_index[name] = index

        dtype_code = tensor["data_type"]
        dtype_info = DTYPE_INFO.get(dtype_code)
        element_count = _element_count(tensor["dims"])

        if dtype_info is None or dtype_code == 0:
            issues.append({
                "code": "INVALID_TENSOR",
                "message": f"Tensor {name!r}: unsupported or undefined TensorProto.DataType {dtype_code}",
            })
            initializer_reports.append({
                "name": name,
                "data_type": f"UNKNOWN({dtype_code})",
                "dims": list(tensor["dims"]),
                "element_count": 0,
                "byte_size": 0,
                "storage": "invalid",
                "sha256_prefix": None,
            })
            continue

        dtype_name, itemsize = dtype_info
        is_external = (tensor["data_location"] == DATA_LOCATION_EXTERNAL
                       or bool(tensor["external"]))

        if is_external:
            metadata = _merge_external(tensor["external"])
            ext_entry, ext_issues, sha_prefix = _audit_external_tensor(
                path, tensor, metadata, itemsize, element_count)
            issues.extend(ext_issues)
            external_reports.append(ext_entry)
            initializer_reports.append({
                "name": name,
                "data_type": dtype_name,
                "dims": list(tensor["dims"]),
                "element_count": element_count,
                "byte_size": element_count * itemsize if isinstance(itemsize, int) else 0,
                "storage": "external",
                "sha256_prefix": sha_prefix,
            })
            continue

        canonical, storage = _extract_canonical_bytes(tensor, itemsize)
        if dtype_code == 8:  # STRING: variable-length payload
            if canonical is None:
                issues.append({
                    "code": "INVALID_TENSOR",
                    "message": f"Tensor {name!r}: STRING initializer has no string_data payload",
                })
                sha_prefix = None
                byte_size = 0
                reported_count = len(tensor["string_data"]) or element_count
            else:
                sha_prefix = hashlib.sha256(canonical).hexdigest()[:16]
                byte_size = len(canonical)
                reported_count = len(tensor["string_data"]) or element_count
        else:
            expected_size = element_count * itemsize
            if canonical is None or len(canonical) != expected_size:
                actual = len(canonical) if canonical is not None else 0
                issues.append({
                    "code": "INVALID_TENSOR",
                    "message": (f"Tensor {name!r} ({dtype_name}, dims={list(tensor['dims'])}): "
                                f"expected {expected_size} canonical bytes in {storage}, found {actual}"),
                })
                sha_prefix = None
                byte_size = expected_size
                reported_count = element_count
            else:
                sha_prefix = hashlib.sha256(canonical).hexdigest()[:16]
                byte_size = expected_size
                reported_count = element_count

        initializer_reports.append({
            "name": name,
            "data_type": dtype_name,
            "dims": list(tensor["dims"]),
            "element_count": reported_count,
            "byte_size": byte_size,
            "storage": storage,
            "sha256_prefix": sha_prefix,
        })

    # ---- SSA output uniqueness / duplicate outputs ------------------------
    output_occurrences = {}
    producer = {}
    for node_index, node in enumerate(graph["nodes"]):
        for position, output_name in enumerate(node["outputs"]):
            if output_name == "":  # omitted optional output
                continue
            output_occurrences.setdefault(output_name, []).append((node_index, position))
            producer.setdefault(output_name, node_index)

    for output_name, locations in output_occurrences.items():
        if len(locations) > 1:
            details = ", ".join(f"node #{ni} output[{pos}]" for ni, pos in locations)
            issues.append({
                "code": "DUPLICATE_OUTPUT",
                "message": f"Output tensor {output_name!r} is produced {len(locations)} times ({details}); SSA requires a single producer",
            })

    seen_graph_outputs = set()
    for output_name in graph["outputs"]:
        if output_name == "":
            continue
        if output_name in seen_graph_outputs:
            issues.append({
                "code": "DUPLICATE_OUTPUT",
                "message": f"Graph output {output_name!r} is listed more than once in GraphProto.output",
            })
        seen_graph_outputs.add(output_name)

    # ---- Undefined references (empty string == optional absent input) -----
    defined_names = set(graph["inputs"]) | set(initializer_index) | set(output_occurrences)
    for node_index, node in enumerate(graph["nodes"]):
        for input_name in node["inputs"]:
            if input_name == "":
                # ONNX encodes an omitted optional input as the empty string.
                continue
            if input_name not in defined_names:
                issues.append({
                    "code": "UNDEFINED_INPUT",
                    "message": (f"Node #{node_index} ({node.get('op_type') or 'unknown'}) "
                               f"references undefined input {input_name!r}"),
                })

    # ---- Static cycle detection over the data-dependency graph ------------
    cycle_description = _find_graph_cycle(graph["nodes"], producer)
    if cycle_description is not None:
        issues.append({
            "code": "GRAPH_CYCLE",
            "message": f"Static dependency cycle detected in computation graph: {cycle_description}",
        })

    return {
        "valid": not issues,
        "error": None,
        "ir_version": model["ir_version"],
        "producer_name": model["producer_name"],
        "opset_imports": model["opset_imports"],
        "graph_name": graph["name"],
        "inputs": graph["inputs"],
        "outputs": graph["outputs"],
        "node_count": len(graph["nodes"]),
        "initializers": initializer_reports,
        "external_weights": external_reports,
        "issues": issues,
    }
