"""Unit tests for onnxgraph.

The suite builds binary ``ModelProto`` fixtures with a tiny hand-rolled
protobuf wire builder (the project is zero-dependency, exactly like the
auditor under test) and locks in the audit contract from ``README.md``:

* the shipped ``fixtures/audit_ext_opt.onnx`` must audit cleanly after
  the empty-optional-input / typed-storage / external-weight fixes;
* packed and unpacked numeric tensor fields across FLOAT, FLOAT16,
  BFLOAT16, INT8/UINT8, INT32/INT64, DOUBLE/UINT64;
* graph checks: undefined refs (with ``""`` optional inputs allowed),
  duplicate outputs, duplicate initializers and static cycles;
* ir_version / opset validation;
* external-weight path-traversal and offset/length bounds auditing;
* CLI exit codes and JSON report shape.
"""
import hashlib
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

# Allow direct execution (``python3 tests/test_onnxgraph.py``) as well as
# ``python3 -m unittest`` from the repository root.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from onnxgraph import OnnxError, audit_model  # noqa: E402
import onnx_audit  # noqa: E402

FIXTURES = ROOT / "fixtures"


# ---------------------------------------------------------------------------
# Minimal protobuf wire builder (mirrors onnx/onnx.proto3 field numbers)
# ---------------------------------------------------------------------------

def varint(value):
    """Encode a (possibly negative) integer as an unsigned base-128 varint."""
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def tag(field_number, wire_type):
    return varint((field_number << 3) | wire_type)


def fvar(field_number, value):
    """A varint field (wire type 0)."""
    return tag(field_number, 0) + varint(value)


def fbytes(field_number, payload):
    """A length-delimited field (wire type 2)."""
    payload = bytes(payload)
    return tag(field_number, 2) + varint(len(payload)) + payload


def fstr(field_number, text):
    return fbytes(field_number, text.encode("utf-8"))


def packed_varints(values):
    return b"".join(varint(value) for value in values)


def make_node(op_type, inputs=(), outputs=(), name=""):
    """Build a NodeProto message."""
    out = b"".join(fstr(1, item) for item in inputs)   # NodeProto.input
    out += b"".join(fstr(2, item) for item in outputs)  # NodeProto.output
    if name:
        out += fstr(3, name)                            # NodeProto.name
    return out + fstr(4, op_type)                       # NodeProto.op_type


def make_external_std(location=None, offset=None, length=None, checksum=None):
    """Build a spec ExternalData message (TensorProto field 16 payload)."""
    out = b""
    if location is not None:
        out += fstr(1, location)     # ExternalData.location
    if offset is not None:
        out += fvar(2, offset)       # ExternalData.offset (uint64)
    if length is not None:
        out += fvar(3, length)       # ExternalData.length (uint64)
    if checksum is not None:
        out += fstr(4, checksum)     # ExternalData.checksum
    return out


def make_tensor(name, data_type, dims=(), *, raw=None, floats=None,
                doubles=None, int32s=None, int64s=None, uint64s=None,
                strings=None, packed_dims=True, packed_scalars=True,
                data_location=None, external=None, kv_pairs=None):
    """Build a TensorProto message with the requested storage encoding."""
    out = b""
    if dims is not None:
        if packed_dims:
            out += fbytes(1, packed_varints(dims))       # packed dims
        else:
            out += b"".join(fvar(1, dim) for dim in dims)  # unpacked dims
    out += fvar(2, data_type)                            # data_type
    out += fstr(8, name)                                 # name
    if raw is not None:
        out += fbytes(9, raw)                            # raw_data
    if floats is not None:
        if packed_scalars:
            out += fbytes(4, b"".join(struct.pack("<f", v) for v in floats))
        else:
            out += b"".join(tag(4, 5) + struct.pack("<f", v) for v in floats)
    if doubles is not None:
        if packed_scalars:
            out += fbytes(10, b"".join(struct.pack("<d", v) for v in doubles))
        else:
            out += b"".join(tag(10, 1) + struct.pack("<d", v) for v in doubles)
    if int32s is not None:
        if packed_scalars:
            out += fbytes(5, packed_varints(int32s))
        else:
            out += b"".join(fvar(5, v) for v in int32s)
    if int64s is not None:
        if packed_scalars:
            out += fbytes(7, packed_varints(int64s))
        else:
            out += b"".join(fvar(7, v) for v in int64s)
    if uint64s is not None:
        if packed_scalars:
            out += fbytes(11, packed_varints(uint64s))
        else:
            out += b"".join(fvar(11, v) for v in uint64s)
    if strings is not None:
        out += b"".join(fbytes(6, item.encode("utf-8")) for item in strings)
    if external is not None:
        out += fbytes(16, external)                      # external_data
    if kv_pairs is not None:
        # Fixture encoding: repeated field-13 {key string=1, value=2}.
        for key, value in kv_pairs:
            if isinstance(value, int):
                message = fstr(1, key) + fvar(2, value)
            else:
                message = fstr(1, key) + fstr(2, str(value))
            out += fbytes(13, message)
    if data_location is not None:
        out += fvar(14, data_location)                   # data_location
    return out


def make_model(nodes=(), initializers=(), inputs=("x",), outputs=("y",),
               ir_version=9, opsets=(("", 19),), graph_name="test_graph",
               producer_name="test-exporter", include_ir=True,
               include_opset=True):
    """Build a complete ModelProto binary."""
    graph = b"".join(fbytes(1, node) for node in nodes)       # GraphProto.node
    graph += fstr(2, graph_name)                              # GraphProto.name
    graph += b"".join(fbytes(5, tensor) for tensor in initializers)  # initializer
    graph += b"".join(fbytes(11, fstr(1, name)) for name in inputs)  # input
    graph += b"".join(fbytes(12, fstr(1, name)) for name in outputs)  # output

    model = b""
    if include_ir:
        model += fvar(1, ir_version)                       # ModelProto.ir_version
    if producer_name is not None:
        model += fstr(2, producer_name)                    # producer_name
    if include_opset:
        for domain, version in opsets:
            opset = fstr(1, domain) + fvar(2, version)
            model += fbytes(8, opset)                      # opset_import
    model += fbytes(7, graph)                              # ModelProto.graph
    return model


def sha16(data):
    return hashlib.sha256(data).hexdigest()[:16]


class Sandbox:
    """A private temporary model directory tree."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="onnxgraph-test-"))
        self.model_dir = self.root / "models"
        self.model_dir.mkdir(parents=True)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def path(self, relative):
        return self.model_dir / relative

    def write(self, relative, data):
        target = self.model_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def audit_bytes(self, data, name="model.onnx"):
        return audit_model(self.write(name, data))


class AuditTestCase(unittest.TestCase):
    def setUp(self):
        self.sandbox = Sandbox()
        self.addCleanup(self.sandbox.cleanup)

    def audit_graph(self, nodes, initializers=(), inputs=("x",),
                    outputs=("y",), **model_kwargs):
        data = make_model(nodes=nodes, initializers=initializers,
                          inputs=inputs, outputs=outputs, **model_kwargs)
        return self.sandbox.audit_bytes(data)

    def codes(self, report):
        return [issue["code"] for issue in report["issues"]]

    def issue_messages(self, report, code):
        return [issue["message"] for issue in report["issues"] if issue["code"] == code]


# ---------------------------------------------------------------------------
# Original smoke tests (kept verbatim in intent)
# ---------------------------------------------------------------------------

class TestOnnxGraphBasic(unittest.TestCase):
    def test_basic_linear_model(self):
        rep = audit_model(FIXTURES / "basic_linear.onnx")
        self.assertTrue(rep["valid"])
        self.assertEqual(rep["error"], None)
        self.assertEqual(rep["ir_version"], 8)
        self.assertEqual(rep["producer_name"], "onnx-exporter")
        self.assertEqual(rep["opset_imports"], [{"domain": "", "version": 17}])
        self.assertEqual(rep["graph_name"], "basic_linear")
        self.assertEqual(rep["inputs"], ["x"])
        self.assertEqual(rep["outputs"], ["y"])
        self.assertEqual(rep["node_count"], 2)
        self.assertEqual([x["name"] for x in rep["initializers"]], ["W", "B"])
        by_name = {item["name"]: item for item in rep["initializers"]}
        self.assertEqual(by_name["W"]["data_type"], "FLOAT")
        self.assertEqual(by_name["W"]["dims"], [2, 2])
        self.assertEqual(by_name["W"]["element_count"], 4)
        self.assertEqual(by_name["W"]["byte_size"], 16)
        self.assertEqual(by_name["W"]["storage"], "raw_data")
        self.assertEqual(by_name["W"]["sha256_prefix"], "1933805cf8e11790")
        self.assertEqual(by_name["B"]["sha256_prefix"], "d5c86aaabcf6420c")
        self.assertEqual(rep["external_weights"], [])
        self.assertEqual(rep["issues"], [])

    def test_truncated_binary_raises(self):
        bad = FIXTURES / "_tmp_bad.onnx"
        bad.write_bytes(b"\x08\x08\x3a\x7f")
        try:
            with self.assertRaises(Exception):
                audit_model(bad)
        finally:
            bad.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# The exact repro fixture from the task description must be a valid model
# ---------------------------------------------------------------------------

class TestAuditExtOptFixture(unittest.TestCase):
    def setUp(self):
        self.report = audit_model(FIXTURES / "audit_ext_opt.onnx")

    def test_command_fixture_is_valid(self):
        rep = self.report
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertIsNone(rep["error"])
        self.assertEqual(rep["issues"], [])
        self.assertEqual(rep["ir_version"], 9)
        self.assertEqual(rep["producer_name"], "onnx-exporter")
        self.assertEqual(rep["opset_imports"], [{"domain": "", "version": 19}])
        self.assertEqual(rep["graph_name"], "audit_ext_opt")
        self.assertEqual(rep["inputs"], ["x"])
        self.assertEqual(rep["outputs"], ["y"])
        self.assertEqual(rep["node_count"], 4)

    def test_initializer_decoding(self):
        by_name = {item["name"]: item for item in self.report["initializers"]}
        self.assertEqual(list(by_name), ["W_ext", "max_val", "scale_bf16", "meta_idx"])

        w_ext = by_name["W_ext"]
        self.assertEqual(w_ext["data_type"], "FLOAT")
        self.assertEqual(w_ext["dims"], [2, 2])  # packed dims 02 02
        self.assertEqual(w_ext["element_count"], 4)
        self.assertEqual(w_ext["byte_size"], 16)
        self.assertEqual(w_ext["storage"], "external")
        self.assertEqual(w_ext["sha256_prefix"], "77997531e78667ca")

        max_val = by_name["max_val"]  # FLOAT carried in packed float_data
        self.assertEqual(max_val["data_type"], "FLOAT")
        self.assertEqual(max_val["dims"], [1])
        self.assertEqual(max_val["element_count"], 1)
        self.assertEqual(max_val["byte_size"], 4)
        self.assertEqual(max_val["storage"], "float_data")
        self.assertEqual(max_val["sha256_prefix"], "fedcca07b1ccdacc")

        bf16 = by_name["scale_bf16"]  # BFLOAT16 patterns in packed int32_data
        self.assertEqual(bf16["data_type"], "BFLOAT16")
        self.assertEqual(bf16["dims"], [2])
        self.assertEqual(bf16["element_count"], 2)
        self.assertEqual(bf16["byte_size"], 4)
        self.assertEqual(bf16["storage"], "int32_data")
        self.assertEqual(bf16["sha256_prefix"], "54114f538801f667")

        meta = by_name["meta_idx"]  # INT64 with a 10-byte negative varint
        self.assertEqual(meta["data_type"], "INT64")
        self.assertEqual(meta["dims"], [2])
        self.assertEqual(meta["element_count"], 2)
        self.assertEqual(meta["byte_size"], 16)
        self.assertEqual(meta["storage"], "int64_data")
        self.assertEqual(meta["sha256_prefix"], "8b7fb8c44dc2626e")

    def test_external_weight_audit_entry(self):
        self.assertEqual(len(self.report["external_weights"]), 1)
        self.assertEqual(self.report["external_weights"][0], {
            "name": "W_ext",
            "location": "weights.bin",
            "offset": 16,
            "length": 16,
            "expected_bytes": 16,
            "safe": True,
            "sha256_prefix": "77997531e78667ca",
        })

    def test_cli_subprocess_exits_zero_and_prints_valid_json(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "onnx_audit.py"),
             str(FIXTURES / "audit_ext_opt.onnx")],
            cwd=str(ROOT), capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(reports[0]["issues"], [])


# ---------------------------------------------------------------------------
# Wire parser hardening
# ---------------------------------------------------------------------------

class TestWireParser(unittest.TestCase):
    def test_truncated_length_delimited_raises_onnx_error(self):
        sandbox = Sandbox()
        self.addCleanup(sandbox.cleanup)
        path = sandbox.write("bad.onnx", b"\x08\x08\x3a\x7f")
        with self.assertRaises(OnnxError):
            audit_model(path)

    def test_truncated_varint_raises(self):
        sandbox = Sandbox()
        self.addCleanup(sandbox.cleanup)
        path = sandbox.write("bad.onnx", b"\x08\xff")  # ir_version varint never ends
        with self.assertRaises(OnnxError):
            audit_model(path)

    def test_unknown_wire_type_raises(self):
        sandbox = Sandbox()
        self.addCleanup(sandbox.cleanup)
        # tag field 1 wire type 3 (start group) is unsupported
        path = sandbox.write("bad.onnx", b"\x0b")
        with self.assertRaises(OnnxError):
            audit_model(path)

    def test_packed_and_unpacked_dims_decode_identically(self):
        from onnxgraph import auditor as aud
        packed = make_tensor("t", 1, [2, 3])
        unpacked = make_tensor("t", 1, [2, 3], packed_dims=False)
        self.assertEqual(aud._parse_tensor(packed)["dims"], [2, 3])
        self.assertEqual(aud._parse_tensor(unpacked)["dims"], [2, 3])

    def test_ten_byte_negative_int64_varint(self):
        from onnxgraph import auditor as aud
        tensor_bytes = make_tensor("m", 7, [2], int64s=[-4, 12])
        parsed = aud._parse_tensor(tensor_bytes)
        canonical, storage = aud._extract_canonical_bytes(parsed, 8)
        self.assertEqual(storage, "int64_data")
        self.assertEqual(canonical,
                         bytes.fromhex("fcffffffffffffff") + (12).to_bytes(8, "little"))


# ---------------------------------------------------------------------------
# Empty-string optional inputs / outputs
# ---------------------------------------------------------------------------

class TestOptionalEmptyReferences(AuditTestCase):
    def test_empty_string_optional_input_is_not_undefined(self):
        max_val = make_tensor("max_val", 1, [1], floats=[6.0])
        nodes = [
            make_node("Identity", ["x"], ["h1"]),
            make_node("Clip", ["h1", "", "max_val"], ["y"]),  # omitted min
        ]
        rep = self.audit_graph(nodes, initializers=[max_val])
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertNotIn("UNDEFINED_INPUT", self.codes(rep))

    def test_empty_string_optional_output_allowed(self):
        nodes = [make_node("Dropout", ["x"], ["y", ""])]
        rep = self.audit_graph(nodes, outputs=["y"])
        self.assertTrue(rep["valid"], msg=rep["issues"])

    def test_non_empty_undefined_input_still_reported(self):
        nodes = [make_node("Identity", ["x", "ghost"], ["y"])]
        rep = self.audit_graph(nodes)
        self.assertFalse(rep["valid"])
        self.assertIn("UNDEFINED_INPUT", self.codes(rep))
        self.assertTrue(any("ghost" in m for m in self.issue_messages(rep, "UNDEFINED_INPUT")))


# ---------------------------------------------------------------------------
# Tensor storage / dtype coverage
# ---------------------------------------------------------------------------

class TestTensorStorage(AuditTestCase):
    def _audit_tensor(self, tensor_bytes):
        nodes = [make_node("Identity", ["x"], ["y"])]
        return self.audit_graph(nodes, initializers=[tensor_bytes])

    def test_raw_float32(self):
        payload = struct.pack("<2f", 1.0, 2.0)
        rep = self._audit_tensor(make_tensor("W", 1, [2], raw=payload))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["storage"], "raw_data")
        self.assertEqual(item["byte_size"], 8)
        self.assertEqual(item["sha256_prefix"], sha16(payload))

    def test_packed_float_data(self):
        payload = struct.pack("<2f", 1.0, 2.0)
        rep = self._audit_tensor(make_tensor("W", 1, [2], floats=[1.0, 2.0]))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["storage"], "float_data")
        self.assertEqual(item["byte_size"], 8)
        self.assertEqual(item["sha256_prefix"], sha16(payload))

    def test_unpacked_float_data(self):
        payload = struct.pack("<2f", 1.0, 2.0)
        rep = self._audit_tensor(make_tensor("W", 1, [2], floats=[1.0, 2.0],
                                             packed_scalars=False))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["storage"], "float_data")
        self.assertEqual(item["sha256_prefix"], sha16(payload))

    def test_packed_and_unpacked_int32_data(self):
        canonical = struct.pack("<2i", 10, 20)
        for packed in (True, False):
            rep = self._audit_tensor(make_tensor("I", 6, [2], int32s=[10, 20],
                                                 packed_scalars=packed))
            item = rep["initializers"][0]
            self.assertTrue(rep["valid"], msg=rep["issues"])
            self.assertEqual(item["data_type"], "INT32")
            self.assertEqual(item["storage"], "int32_data")
            self.assertEqual(item["byte_size"], 8)
            self.assertEqual(item["sha256_prefix"], sha16(canonical))

    def test_bfloat16_patterns_in_int32_data(self):
        canonical = struct.pack("<2H", 0x3F80, 0x4000)  # 1.0, 2.0 bf16
        rep = self._audit_tensor(make_tensor("B", 16, [2], int32s=[0x3F80, 0x4000]))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["data_type"], "BFLOAT16")
        self.assertEqual(item["byte_size"], 4)
        self.assertEqual(item["sha256_prefix"], sha16(canonical))

    def test_float16_patterns_in_int32_data(self):
        canonical = struct.pack("<2H", 0x3C00, 0x4000)  # fp16 1.0, 2.0
        rep = self._audit_tensor(make_tensor("H", 10, [2], int32s=[0x3C00, 0x4000]))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["data_type"], "FLOAT16")
        self.assertEqual(item["byte_size"], 4)
        self.assertEqual(item["sha256_prefix"], sha16(canonical))

    def test_uint8_and_int8_raw_bytes(self):
        rep_u = self._audit_tensor(make_tensor("U", 2, [3], raw=b"\x01\x02\x03"))
        u = rep_u["initializers"][0]
        self.assertTrue(rep_u["valid"], msg=rep_u["issues"])
        self.assertEqual(u["data_type"], "UINT8")
        self.assertEqual(u["byte_size"], 3)
        self.assertEqual(u["sha256_prefix"], sha16(b"\x01\x02\x03"))

        rep_i = self._audit_tensor(make_tensor("I8", 3, [2], raw=b"\xff\x01"))
        i8 = rep_i["initializers"][0]
        self.assertTrue(rep_i["valid"], msg=rep_i["issues"])
        self.assertEqual(i8["data_type"], "INT8")
        self.assertEqual(i8["byte_size"], 2)
        self.assertEqual(i8["sha256_prefix"], sha16(b"\xff\x01"))

    def test_uint8_values_in_int32_data_narrow_to_one_byte(self):
        rep = self._audit_tensor(make_tensor("U", 2, [2], int32s=[200, 1]))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["byte_size"], 2)
        self.assertEqual(item["sha256_prefix"], sha16(b"\xc8\x01"))

    def test_int64_negative_packed_varint(self):
        canonical = (-(4)).to_bytes(8, "little", signed=True) + (12).to_bytes(8, "little")
        rep = self._audit_tensor(make_tensor("M", 7, [2], int64s=[-4, 12]))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["data_type"], "INT64")
        self.assertEqual(item["byte_size"], 16)
        self.assertEqual(item["sha256_prefix"], sha16(canonical))

    def test_packed_double_and_uint64(self):
        payload_d = struct.pack("<d", 1.5)
        rep_d = self._audit_tensor(make_tensor("D", 11, [1], doubles=[1.5]))
        d = rep_d["initializers"][0]
        self.assertTrue(rep_d["valid"], msg=rep_d["issues"])
        self.assertEqual(d["data_type"], "DOUBLE")
        self.assertEqual(d["storage"], "double_data")
        self.assertEqual(d["byte_size"], 8)
        self.assertEqual(d["sha256_prefix"], sha16(payload_d))

        rep_u = self._audit_tensor(make_tensor("U64", 13, [1], uint64s=[(1 << 64) - 1]))
        u = rep_u["initializers"][0]
        self.assertTrue(rep_u["valid"], msg=rep_u["issues"])
        self.assertEqual(u["data_type"], "UINT64")
        self.assertEqual(u["byte_size"], 8)
        self.assertEqual(u["storage"], "uint64_data")
        self.assertEqual(u["sha256_prefix"], sha16(b"\xff" * 8))

    def test_bool_tensor(self):
        rep = self._audit_tensor(make_tensor("B", 9, [3], raw=b"\x01\x00\x01"))
        item = rep["initializers"][0]
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(item["data_type"], "BOOL")
        self.assertEqual(item["byte_size"], 3)

    def test_raw_size_mismatch_is_invalid_tensor(self):
        rep = self._audit_tensor(make_tensor("W", 1, [2], raw=b"\x00\x00\x00\x00"))
        self.assertFalse(rep["valid"])
        self.assertIn("INVALID_TENSOR", self.codes(rep))
        item = rep["initializers"][0]
        self.assertEqual(item["sha256_prefix"], None)
        self.assertEqual(item["byte_size"], 8)  # declared shape still drives expected size

    def test_typed_element_count_mismatch_is_invalid_tensor(self):
        rep = self._audit_tensor(
            make_tensor("B", 16, [3], int32s=[0x3F80, 0x4000]))  # 2 elems vs dims [3]
        self.assertIn("INVALID_TENSOR", self.codes(rep))
        self.assertIsNone(rep["initializers"][0]["sha256_prefix"])

    def test_unknown_dtype_is_invalid_tensor(self):
        rep = self._audit_tensor(make_tensor("X", 99, [1], raw=b"\x00"))
        self.assertIn("INVALID_TENSOR", self.codes(rep))
        item = rep["initializers"][0]
        self.assertEqual(item["data_type"], "UNKNOWN(99)")
        self.assertEqual(item["storage"], "invalid")
        self.assertEqual(item["element_count"], 0)
        self.assertEqual(item["byte_size"], 0)
        self.assertIsNone(item["sha256_prefix"])

    def test_undefined_dtype_zero_is_invalid_tensor(self):
        rep = self._audit_tensor(make_tensor("Z", 0, [1], raw=b""))
        self.assertIn("INVALID_TENSOR", self.codes(rep))
        self.assertEqual(rep["initializers"][0]["data_type"], "UNKNOWN(0)")


# ---------------------------------------------------------------------------
# Graph topology / SSA checks
# ---------------------------------------------------------------------------

class TestGraphValidation(AuditTestCase):
    def test_plain_dag_is_valid(self):
        nodes = [
            make_node("MatMul", ["x", "W"], ["h1"]),
            make_node("Relu", ["h1"], ["h2"]),
            make_node("Add", ["h2", "B"], ["y"]),
        ]
        inits = [
            make_tensor("W", 1, [2, 2], raw=b"\x00" * 16),
            make_tensor("B", 1, [2], raw=b"\x00" * 8),
        ]
        rep = self.audit_graph(nodes, initializers=inits)
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(self.codes(rep), [])

    def test_forward_reference_in_node_order_is_resolved(self):
        # Consumer node appears before the node that produces its input.
        nodes = [
            make_node("Relu", ["h"], ["y"]),
            make_node("Add", ["x", "w"], ["h"]),
        ]
        inits = [make_tensor("w", 1, [1], raw=b"\x00\x00\x00\x00")]
        rep = self.audit_graph(nodes, initializers=inits)
        self.assertTrue(rep["valid"], msg=rep["issues"])

    def test_self_loop_detected(self):
        nodes = [make_node("Identity", ["y"], ["y"])]
        rep = self.audit_graph(nodes, inputs=["x"])
        self.assertIn("GRAPH_CYCLE", self.codes(rep))
        message = self.issue_messages(rep, "GRAPH_CYCLE")[0]
        self.assertIn("Identity", message)

    def test_two_node_cycle_detected(self):
        nodes = [
            make_node("Add", ["x", "b"], ["a"]),
            make_node("Mul", ["a"], ["b"]),
        ]
        rep = self.audit_graph(nodes)
        self.assertIn("GRAPH_CYCLE", self.codes(rep))
        self.assertTrue(any("Add" in m and "Mul" in m for m in
                            self.issue_messages(rep, "GRAPH_CYCLE")))

    def test_duplicate_output_from_two_nodes(self):
        nodes = [
            make_node("Identity", ["x"], ["h"]),
            make_node("Relu", ["x"], ["h"]),
        ]
        rep = self.audit_graph(nodes, outputs=["h"])
        self.assertIn("DUPLICATE_OUTPUT", self.codes(rep))
        self.assertTrue(any("h" in m for m in self.issue_messages(rep, "DUPLICATE_OUTPUT")))

    def test_duplicate_output_within_one_node(self):
        nodes = [make_node("Split", ["x"], ["y", "y"])]
        rep = self.audit_graph(nodes, outputs=["y"])
        self.assertIn("DUPLICATE_OUTPUT", self.codes(rep))

    def test_duplicate_graph_output_name(self):
        nodes = [make_node("Identity", ["x"], ["y"])]
        rep = self.audit_graph(nodes, outputs=["y", "y"])
        self.assertIn("DUPLICATE_OUTPUT", self.codes(rep))

    def test_duplicate_initializer_names(self):
        weight = make_tensor("W", 1, [1], raw=struct.pack("<f", 1.0))
        nodes = [make_node("Identity", ["x"], ["y"])]
        rep = self.audit_graph(nodes, initializers=[weight, weight])
        self.assertIn("DUPLICATE_INITIALIZER", self.codes(rep))
        self.assertTrue(any("W" in m for m in
                            self.issue_messages(rep, "DUPLICATE_INITIALIZER")))

    def test_all_violations_accumulate_in_one_report(self):
        nodes = [
            make_node("Add", ["x", "b"], ["a"]),
            make_node("Mul", ["a", "ghost"], ["b"]),
        ]
        weight = make_tensor("W", 1, [1], raw=struct.pack("<f", 1.0))
        rep = self.audit_graph(nodes, initializers=[weight, weight])
        codes = self.codes(rep)
        for expected in ("GRAPH_CYCLE", "UNDEFINED_INPUT", "DUPLICATE_INITIALIZER"):
            self.assertIn(expected, codes)


# ---------------------------------------------------------------------------
# Version validation
# ---------------------------------------------------------------------------

class TestVersionValidation(AuditTestCase):
    def test_ir_version_zero_rejected(self):
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])], ir_version=0)
        self.assertIn("INVALID_IR_VERSION", self.codes(rep))
        self.assertEqual(rep["ir_version"], 0)

    def test_ir_version_sentinel_rejected(self):
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])], ir_version=999)
        self.assertIn("INVALID_IR_VERSION", self.codes(rep))

    def test_opset_version_zero_rejected(self):
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               opsets=(("", 0),))
        self.assertIn("INVALID_OPSET", self.codes(rep))

    def test_opset_version_sentinel_rejected(self):
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               opsets=(("", 999),))
        self.assertIn("INVALID_OPSET", self.codes(rep))

    def test_custom_domain_opset_accepted(self):
        rep = self.audit_graph(
            [make_node("Identity", ["x"], ["y"])],
            opsets=(("ai.onnx.ml", 3), ("", 19)),
        )
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(rep["opset_imports"],
                         [{"domain": "ai.onnx.ml", "version": 3},
                          {"domain": "", "version": 19}])

    def test_missing_opset_import_rejected(self):
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               include_opset=False)
        self.assertIn("INVALID_OPSET", self.codes(rep))


# ---------------------------------------------------------------------------
# External weight auditing
# ---------------------------------------------------------------------------

class TestExternalWeights(AuditTestCase):
    def test_spec_standard_external_happy_path(self):
        blob = struct.pack("<4f", 0.5, -1.0, 1.5, 2.0)
        self.sandbox.write("weights.bin", blob)
        tensor = make_tensor(
            "W_ext", 1, [2, 2],
            external=make_external_std("weights.bin", offset=0, length=16),
            data_location=1,
        )
        rep = self.audit_graph([make_node("MatMul", ["x", "W_ext"], ["y"])],
                               initializers=[tensor])
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(len(rep["external_weights"]), 1)
        entry = rep["external_weights"][0]
        self.assertEqual(entry, {
            "name": "W_ext", "location": "weights.bin", "offset": 0,
            "length": 16, "expected_bytes": 16, "safe": True,
            "sha256_prefix": sha16(blob),
        })
        init = rep["initializers"][0]
        self.assertEqual(init["storage"], "external")
        self.assertEqual(init["sha256_prefix"], sha16(blob))

    def test_fixture_keyvalue_external_encoding_happy_path(self):
        shutil.copy(FIXTURES / "weights.bin", self.sandbox.path("weights.bin"))
        tensor = make_tensor(
            "W_ext", 1, [2, 2],
            kv_pairs=[("location", "weights.bin"),
                      ("offset", "16"),
                      ("length", "16")],
            data_location=1,
        )
        rep = self.audit_graph([make_node("MatMul", ["x", "W_ext"], ["y"])],
                               initializers=[tensor])
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertEqual(rep["external_weights"][0], {
            "name": "W_ext", "location": "weights.bin", "offset": 16,
            "length": 16, "expected_bytes": 16, "safe": True,
            "sha256_prefix": "77997531e78667ca",
        })

    def test_dotdot_path_traversal_rejected(self):
        evil = self.sandbox.root / "evil.bin"
        evil.write_bytes(b"evil-weight-payload")
        tensor = make_tensor(
            "W", 1, [1],
            external=make_external_std("../evil.bin", offset=0, length=4),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertIn("EXTERNAL_DATA_UNSAFE", self.codes(rep))
        self.assertFalse(rep["external_weights"][0]["safe"])
        self.assertIsNone(rep["external_weights"][0]["sha256_prefix"])

    def test_absolute_path_rejected(self):
        target = self.sandbox.root / "abs.bin"
        target.write_bytes(b"x" * 8)
        tensor = make_tensor(
            "W", 1, [1],
            external=make_external_std(str(target), offset=0, length=4),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertIn("EXTERNAL_DATA_UNSAFE", self.codes(rep))
        self.assertFalse(rep["external_weights"][0]["safe"])

    def test_backslash_traversal_rejected(self):
        tensor = make_tensor(
            "W", 1, [1],
            external=make_external_std(r"..\evil.bin", offset=0, length=4),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertIn("EXTERNAL_DATA_UNSAFE", self.codes(rep))

    def test_subdirectory_path_is_allowed(self):
        blob = b"\x00\x00\x00\x3f" * 4
        self.sandbox.write("sub/weights.bin", blob)
        tensor = make_tensor(
            "W", 1, [4],
            external=make_external_std("sub/weights.bin", offset=0, length=16),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertTrue(rep["valid"], msg=rep["issues"])
        self.assertTrue(rep["external_weights"][0]["safe"])

    def test_offset_beyond_file_is_bounds_violation(self):
        self.sandbox.write("small.bin", b"\x00" * 4)
        tensor = make_tensor(
            "W", 1, [1],
            external=make_external_std("small.bin", offset=10, length=4),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertIn("EXTERNAL_DATA_BOUNDS", self.codes(rep))
        self.assertFalse(rep["external_weights"][0]["safe"])

    def test_range_past_eof_is_bounds_violation(self):
        self.sandbox.write("big.bin", b"x" * 40)
        tensor = make_tensor(
            "W", 1, [4],
            external=make_external_std("big.bin", offset=32, length=16),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertIn("EXTERNAL_DATA_BOUNDS", self.codes(rep))
        message = self.issue_messages(rep, "EXTERNAL_DATA_BOUNDS")[0]
        self.assertIn("[32, 48)", message)

    def test_missing_external_blob_is_bounds_violation(self):
        tensor = make_tensor(
            "W", 1, [1],
            external=make_external_std("missing.bin", offset=0, length=4),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertIn("EXTERNAL_DATA_BOUNDS", self.codes(rep))
        self.assertFalse(rep["external_weights"][0]["safe"])

    def test_external_entry_has_contract_keys(self):
        tensor = make_tensor(
            "W", 1, [1],
            external=make_external_std("w.bin", offset=0, length=4),
            data_location=1,
        )
        rep = self.audit_graph([make_node("Identity", ["x"], ["y"])],
                               initializers=[tensor])
        self.assertEqual(set(rep["external_weights"][0]),
                         {"name", "location", "offset", "length",
                          "expected_bytes", "safe", "sha256_prefix"})


# ---------------------------------------------------------------------------
# CLI behavior
# ---------------------------------------------------------------------------

class TestCli(unittest.TestCase):
    def test_no_args_returns_2(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            rc = onnx_audit.main([])
        self.assertEqual(rc, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("Usage", stderr.getvalue())

    def test_fixture_argument_returns_0_json_array(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = onnx_audit.main([str(FIXTURES / "audit_ext_opt.onnx")])
        self.assertEqual(rc, 0)
        reports = json.loads(stdout.getvalue())
        self.assertIsInstance(reports, list)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["file"], str(FIXTURES / "audit_ext_opt.onnx"))
        self.assertTrue(reports[0]["valid"])

    def test_invalid_model_returns_1_with_issues(self):
        sandbox = Sandbox()
        self.addCleanup(sandbox.cleanup)
        cycle = make_model(nodes=[make_node("Identity", ["y"], ["y"])],
                           inputs=["x"], outputs=["y"])
        path = sandbox.write("cycle.onnx", cycle)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = onnx_audit.main([str(path)])
        self.assertEqual(rc, 1)
        report = json.loads(stdout.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertIsNone(report["error"])
        self.assertIn("GRAPH_CYCLE", [i["code"] for i in report["issues"]])

    def test_wire_error_returns_error_report_with_empty_lists(self):
        sandbox = Sandbox()
        self.addCleanup(sandbox.cleanup)
        path = sandbox.write("truncated.onnx", b"\x08\x08\x3a\x7f")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            rc = onnx_audit.main([str(path)])
        self.assertEqual(rc, 1)
        report = json.loads(stdout.getvalue())[0]
        self.assertFalse(report["valid"])
        self.assertTrue(report["error"])
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["initializers"], [])
        self.assertEqual(report["external_weights"], [])
        self.assertEqual(report["node_count"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
