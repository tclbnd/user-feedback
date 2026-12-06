import base64
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

from tusupload import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
ROOT = FIXTURES.parent


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64bytes(raw):
    return base64.b64encode(raw).decode("ascii")


def headers(**extra):
    result = {"Tus-Resumable": "1.0.0"}
    result.update(extra)
    return result


def make_request(method, path, at=0, hdrs=None, body="", hold=None):
    req = {"at": at, "method": method, "path": path, "headers": hdrs or {}, "body": body}
    if hold is not None:
        req["hold"] = hold
    return req


def run_case(requests, server=None, name="unit"):
    payload = {"name": name, "requests": requests}
    if server is not None:
        payload["server"] = server
    return evaluate_case(payload)


def state(status, **overrides):
    """Build the seven-field response shape used by the replay report."""
    result = {
        "status": status,
        "location": None,
        "offset": None,
        "length": None,
        "defer": None,
        "expires": None,
        "concat": None,
    }
    result.update(overrides)
    return result


class BasicUploadTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_tusupload.json")
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 200, 204, 409, 204, 404, 412, 200])
        self.assertEqual(rep["responses"][0]["location"], "/files/1")
        self.assertEqual(rep["responses"][4]["offset"], 11)
        self.assertEqual(rep["uploads"], [{"id": "/files/1", "offset": 11, "length": 11, "data": "hello world",
                                           "concat": None, "metadata": {}}])

    def test_offset_mismatch_keeps_data(self):
        head = {"Tus-Resumable": "1.0.0"}
        patch = dict(head, **{"Content-Type": "application/offset+octet-stream", "Upload-Offset": "2"})
        rep = evaluate_case({"name": "t", "requests": [
            {"at": 0, "method": "POST", "path": "/files", "headers": dict(head, **{"Upload-Length": "4"})},
            {"at": 1, "method": "PATCH", "path": "/files/1", "headers": patch, "body": "ab"}]})
        self.assertEqual(rep["responses"][1]["status"], 409)
        self.assertEqual(rep["uploads"][0]["offset"], 0)

    def test_missing_requests(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "requests": []})


class StrictFixtureReplayTest(unittest.TestCase):
    """The strict fixture must replay item by item against the README contract."""

    @classmethod
    def setUpClass(cls):
        cls.report = load("strict_tusupload.json")

    def test_valid_and_name(self):
        self.assertTrue(self.report["valid"])
        self.assertIsNone(self.report["error"])
        self.assertEqual(self.report["name"], "strict_tusupload")

    def test_status_sequence(self):
        self.assertEqual(
            [r["status"] for r in self.report["responses"]],
            [204, 201, 204, 460, 204, 200, 201, 201, 409, 204,
             423, 201, 204, 413, 201, 410, 204, 404],
        )

    def test_full_response_fields(self):
        expected = [
            state(204),
            state(201, location="/files/1", offset=0, length=None, defer=True, expires=600),
            state(204, offset=14, length=None, defer=True, expires=610),
            state(460),
            state(204, offset=19, length=19, defer=False),
            state(200, offset=19, length=19, defer=False),
            state(201, location="/files/2", offset=4, length=4, defer=False, concat="partial"),
            state(201, location="/files/3", offset=0, length=3, defer=False, expires=660,
                  concat="partial"),
            state(409),  # final concat while /files/3 is still an incomplete partial
            state(204, offset=3, length=3, defer=False, concat="partial"),
            state(423),  # DELETE during the PATCH hold window [80, 110)
            state(201, location="/files/4", offset=7, length=7, defer=False,
                  concat="final;/files/2 https://up.example/files/3"),
            state(204, offset=7, length=7, defer=False,
                  concat="final;/files/2 https://up.example/files/3"),
            state(413),  # Upload-Length 100 exceeds server.max_size 64
            state(201, location="/files/5", offset=0, length=5, defer=False, expires=730),
            state(410),  # at == 130 + 600: the expiry instant already counts as expired
            state(204),  # DELETE completed /files/2 (completed uploads never expire)
            state(404),  # /files/2 was removed
        ]
        self.assertEqual(self.report["responses"], expected)

    def test_final_uploads_list(self):
        self.assertEqual(
            self.report["uploads"],
            [
                {"id": "/files/1", "offset": 19, "length": 19,
                 "data": "季度,收入\nQ1,7\n", "concat": None,
                 "metadata": {"filename": "报告.csv", "draft": None}},
                {"id": "/files/3", "offset": 3, "length": 3, "data": "xyz",
                 "concat": "partial", "metadata": {}},
                {"id": "/files/4", "offset": 7, "length": 7, "data": "abcdxyz",
                 "concat": "final;/files/2 https://up.example/files/3",
                 "metadata": {"filename": "合并.bin"}},
                {"id": "/files/5", "offset": 0, "length": 5, "data": "",
                 "concat": None, "metadata": {}},
            ],
        )

    def test_cli_replays_fixture_offline(self):
        proc = subprocess.run(
            [sys.executable, "-B", "tusupload_check.py",
             str(FIXTURES / "strict_tusupload.json")],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reports = json.loads(proc.stdout)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0]["valid"])
        self.assertEqual(len(reports[0]["responses"]), 18)

    def test_cli_without_arguments_exits_2(self):
        proc = subprocess.run(
            [sys.executable, "-B", "tusupload_check.py"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 2)


class HeaderAndOptionsTest(unittest.TestCase):
    def test_options_without_tus_header_is_204(self):
        rep = run_case([make_request("OPTIONS", "/files", at=0, hdrs={})])
        self.assertEqual(rep["responses"][0], state(204))
        self.assertEqual(rep["uploads"], [])

    def test_lowercase_header_names_accepted(self):
        rep = run_case([
            make_request("POST", "/files", hdrs={
                "tus-resumable": "1.0.0", "upload-length": "4",
            }),
        ])
        self.assertEqual(rep["responses"][0]["status"], 201)
        self.assertEqual(rep["responses"][0]["location"], "/files/1")

    def test_mixed_case_headers_accepted(self):
        rep = run_case([
            make_request("POST", "/files", hdrs={
                "Tus-Resumable": "1.0.0", "Upload-Length": "3",
                "Upload-Metadata": "name " + b64("照片.jpg"),
            }),
        ])
        self.assertEqual(rep["responses"][0]["status"], 201)
        self.assertEqual(rep["uploads"][0]["metadata"], {"name": "照片.jpg"})

    def test_duplicate_case_insensitive_headers_are_schema_errors(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "dup", "requests": [
                make_request("POST", "/files", hdrs={
                    "Tus-Resumable": "1.0.0", "tus-resumable": "1.0.0",
                    "Upload-Length": "1",
                })]})

    def test_bad_tus_version_is_412(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Tus-Resumable": "0.9.0",
                                                           "Upload-Length": "1"})),
        ])
        self.assertEqual(rep["responses"][0]["status"], 412)
        self.assertEqual(rep["uploads"], [])

    def test_unknown_collection_method_is_405(self):
        rep = run_case([make_request("GET", "/files", hdrs=headers())])
        self.assertEqual(rep["responses"][0]["status"], 405)

    def test_unknown_upload_method_is_405(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "1"})),
            make_request("PUT", "/files/1", hdrs=headers()),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 405])


class MetadataTest(unittest.TestCase):
    def test_metadata_decode_and_valueless_null(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "2",
                "Upload-Metadata": "filename " + b64("报告.csv") + ",draft,empty ",
            })),
        ])
        self.assertEqual(rep["responses"][0]["status"], 201)
        self.assertEqual(rep["uploads"][0]["metadata"],
                         {"filename": "报告.csv", "draft": None, "empty": None})

    def test_metadata_bad_base64_is_400_and_changes_nothing(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "2", "Upload-Metadata": "x !!!not-base64!!!",
            })),
        ])
        self.assertEqual(rep["responses"][0]["status"], 400)
        self.assertEqual(rep["uploads"], [])

    def test_metadata_invalid_utf8_is_400(self):
        bad = base64.b64encode(b"\xff\xfe\x00").decode()
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "2", "Upload-Metadata": "x " + bad,
            })),
        ])
        self.assertEqual(rep["responses"][0]["status"], 400)
        self.assertEqual(rep["uploads"], [])


class DeferLengthTest(unittest.TestCase):
    def test_deferred_length_then_declare_on_patch(self):
        rep = run_case([
            make_request("POST", "/files", at=0, hdrs=headers(**{
                "Upload-Defer-Length": "1",
                "Upload-Metadata": "f " + b64("a.txt"),
            })),
            make_request("PATCH", "/files/1", at=1, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="hello "),
            make_request("PATCH", "/files/1", at=2, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "6", "Upload-Length": "11",
            }), body="world"),
            make_request("HEAD", "/files/1", at=3, hdrs=headers()),
        ])
        statuses = [r["status"] for r in rep["responses"]]
        self.assertEqual(statuses, [201, 204, 204, 200])
        self.assertEqual(rep["responses"][0]["length"], None)
        self.assertTrue(rep["responses"][0]["defer"])
        self.assertEqual(rep["responses"][1]["length"], None)
        self.assertTrue(rep["responses"][1]["defer"])
        self.assertEqual(rep["responses"][2]["length"], 11)
        self.assertFalse(rep["responses"][2]["defer"])
        self.assertEqual(rep["responses"][3]["offset"], 11)
        self.assertEqual(rep["uploads"][0]["data"], "hello world")
        self.assertEqual(rep["uploads"][0]["metadata"], {"f": "a.txt"})

    def test_bad_defer_value_is_400(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Defer-Length": "yes"})),
        ])
        self.assertEqual(rep["responses"][0]["status"], 400)


class ChecksumTest(unittest.TestCase):
    def _checksum_header(self, algorithm, body):
        digest = base64.b64encode(hashlib.new(algorithm, body.encode()).digest())
        return f"{algorithm} {digest.decode()}"

    def test_all_supported_algorithms_accept_matching_chunk(self):
        for algorithm in ("sha1", "sha256", "md5"):
            with self.subTest(algorithm=algorithm):
                body = "abc-分片"
                rep = run_case([
                    make_request("POST", "/files", hdrs=headers(**{"Upload-Length":
                                                                   str(len(body.encode()))})),
                    make_request("PATCH", "/files/1", hdrs=headers(**{
                        "Content-Type": "application/offset+octet-stream",
                        "Upload-Offset": "0",
                        "Upload-Checksum": self._checksum_header(algorithm, body),
                    }), body=body),
                ])
                self.assertEqual([r["status"] for r in rep["responses"]], [201, 204])
                self.assertEqual(rep["uploads"][0]["offset"], len(body.encode()))

    def test_checksum_mismatch_is_460_and_keeps_state(self):
        good = self._checksum_header("sha256", "right")
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "10"})),
            make_request("PATCH", "/files/1", at=1, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0", "Upload-Checksum": good,
            }), body="wrong-body"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 460)
        self.assertEqual(rep["uploads"][0]["offset"], 0)
        self.assertEqual(rep["uploads"][0]["data"], "")

    def test_unsupported_algorithm_is_400(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "3"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0", "Upload-Checksum": "crc32 AAAA",
            }), body="abc"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 400)

    def test_malformed_checksum_header_is_400(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "3"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0", "Upload-Checksum": "sha1",
            }), body="abc"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 400)

    def test_checksum_applies_to_post_first_chunk(self):
        body = "abcd"
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Length": "4", "Upload-Concat": "partial",
                "Upload-Checksum": self._checksum_header("md5", body),
            }), body=body),
        ])
        self.assertEqual(rep["responses"][0]["status"], 201)
        self.assertEqual(rep["responses"][0]["offset"], 4)
        self.assertEqual(rep["uploads"][0]["concat"], "partial")

    def test_checksum_mismatch_on_post_creates_nothing(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Length": "4",
                "Upload-Checksum": "sha1 " + b64bytes(b"\x00" * 20),
            }), body="abcd"),
        ])
        self.assertEqual(rep["responses"][0]["status"], 460)
        self.assertEqual(rep["uploads"], [])


class ExpirationTest(unittest.TestCase):
    SERVER = {"max_size": 1024, "expiration": 10}

    def test_expiry_boundary_is_inclusive(self):
        rep = run_case([
            make_request("POST", "/files", at=0, hdrs=headers(**{"Upload-Length": "5"})),
            make_request("HEAD", "/files/1", at=9, hdrs=headers()),
            make_request("HEAD", "/files/1", at=10, hdrs=headers()),
        ], server=self.SERVER)
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 200, 410])
        self.assertEqual(rep["responses"][0]["expires"], 10)
        # Expired uploads are still listed (only DELETE removes them).
        self.assertEqual(len(rep["uploads"]), 1)

    def test_successful_patch_refreshes_expiry(self):
        rep = run_case([
            make_request("POST", "/files", at=0, hdrs=headers(**{"Upload-Length": "10"})),
            make_request("PATCH", "/files/1", at=5, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="ab"),
            make_request("HEAD", "/files/1", at=14, hdrs=headers()),
            make_request("HEAD", "/files/1", at=15, hdrs=headers()),
        ], server=self.SERVER)
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 204, 200, 410])
        self.assertEqual(rep["responses"][1]["expires"], 15)

    def test_completed_upload_never_expires(self):
        rep = run_case([
            make_request("POST", "/files", at=0, hdrs=headers(**{
                "Upload-Length": "3",
                "Content-Type": "application/offset+octet-stream",
            }), body="abc"),
            make_request("HEAD", "/files/1", at=1000, hdrs=headers()),
            make_request("DELETE", "/files/1", at=1001, hdrs=headers()),
        ], server=self.SERVER)
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 200, 204])
        self.assertEqual(rep["responses"][0]["expires"], None)
        self.assertEqual(rep["uploads"], [])

    def test_delete_expired_upload_is_410(self):
        rep = run_case([
            make_request("POST", "/files", at=0, hdrs=headers(**{"Upload-Length": "5"})),
            make_request("DELETE", "/files/1", at=10, hdrs=headers()),
        ], server=self.SERVER)
        self.assertEqual(rep["responses"][1]["status"], 410)
        self.assertEqual(len(rep["uploads"]), 1)


class HoldLockTest(unittest.TestCase):
    def test_patch_and_delete_blocked_inside_hold_head_allowed(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "10"})),
            make_request("PATCH", "/files/1", at=1, hold=10, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="ab"),
            make_request("PATCH", "/files/1", at=5, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "2",
            }), body="c"),
            make_request("DELETE", "/files/1", at=5, hdrs=headers()),
            make_request("HEAD", "/files/1", at=5, hdrs=headers()),
        ])
        statuses = [r["status"] for r in rep["responses"]]
        self.assertEqual(statuses, [201, 204, 423, 423, 200])
        # The blocked PATCH changed nothing.
        self.assertEqual(rep["uploads"][0]["offset"], 2)

    def test_hold_interval_is_half_open(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "10"})),
            make_request("PATCH", "/files/1", at=1, hold=10, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="ab"),
            make_request("DELETE", "/files/1", at=11, hdrs=headers()),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 204, 204])
        self.assertEqual(rep["uploads"], [])

    def test_lock_does_not_block_concat_references(self):
        # /files/1 is a complete partial locked by a long hold; the final
        # creation at an overlapping time must still be able to reference it.
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "3", "Upload-Concat": "partial",
            })),
            make_request("PATCH", "/files/1", at=10, hold=30, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="xyz"),
            make_request("POST", "/files", at=20, hdrs=headers(**{
                "Upload-Concat": "final;/files/1",
            })),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 204, 201])
        final = rep["uploads"][-1]
        self.assertEqual(final["id"], "/files/2")
        self.assertEqual(final["offset"], 3)
        self.assertEqual(final["data"], "xyz")


class ConcatenationTest(unittest.TestCase):
    def _two_partials(self, server=None):
        return [
            make_request("POST", "/files", at=0, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Length": "4", "Upload-Concat": "partial",
            }), body="abcd"),
            make_request("POST", "/files", at=1, hdrs=headers(**{
                "Upload-Length": "3", "Upload-Concat": "partial",
            })),
            make_request("PATCH", "/files/2", at=2, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="xyz"),
        ]

    def test_final_concatenates_local_partials_in_order(self):
        rep = run_case(self._two_partials() + [
            make_request("POST", "/files", at=3, hdrs=headers(**{
                "Upload-Concat": "final;/files/1 /files/2",
                "Upload-Metadata": "name " + b64("合并.bin"),
            })),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]][-1], 201)
        created = rep["responses"][-1]
        self.assertEqual(created["location"], "/files/3")
        self.assertEqual((created["offset"], created["length"]), (7, 7))
        self.assertEqual(created["concat"], "final;/files/1 /files/2")
        final = rep["uploads"][-1]
        self.assertEqual(final["id"], "/files/3")
        self.assertEqual(final["data"], "abcdxyz")
        self.assertEqual(final["metadata"], {"name": "合并.bin"})

    def test_url_reference_maps_to_local_path_and_descriptor_is_echoed(self):
        rep = run_case(self._two_partials() + [
            make_request("POST", "/files", at=3, hdrs=headers(**{
                "Upload-Concat": "final;/files/1 https://up.example/files/2",
            })),
            make_request("PATCH", "/files/3", at=4, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "7",
            }), body=""),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]][-2:], [201, 204])
        self.assertEqual(rep["responses"][-2]["offset"], 7)
        self.assertEqual(rep["responses"][-1]["offset"], 7)
        self.assertEqual(rep["uploads"][-1]["data"], "abcdxyz")
        self.assertEqual(
            rep["uploads"][-1]["concat"],
            "final;/files/1 https://up.example/files/2",
        )

    def test_final_must_not_carry_upload_length(self):
        rep = run_case(self._two_partials() + [
            make_request("POST", "/files", at=3, hdrs=headers(**{
                "Upload-Concat": "final;/files/1 /files/2", "Upload-Length": "7",
            })),
        ])
        self.assertEqual(rep["responses"][-1]["status"], 400)
        self.assertEqual([u["id"] for u in rep["uploads"]], ["/files/1", "/files/2"])

    def test_final_reference_missing_is_404(self):
        rep = run_case(self._two_partials() + [
            make_request("POST", "/files", at=3, hdrs=headers(**{
                "Upload-Concat": "final;/files/1 /files/99",
            })),
        ])
        self.assertEqual(rep["responses"][-1]["status"], 404)

    def test_final_reference_to_plain_upload_is_403(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "2"})),
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Concat": "final;/files/1",
            })),
        ])
        self.assertEqual(rep["responses"][1]["status"], 403)

    def test_final_reference_to_incomplete_partial_is_409(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "3", "Upload-Concat": "partial",
            })),
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Concat": "final;/files/1",
            })),
        ])
        self.assertEqual(rep["responses"][1]["status"], 409)
        # The failed final consumes no id; the next successful creation is /files/2.
        rep2 = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "3", "Upload-Concat": "partial",
            })),
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Concat": "final;/files/1",
            })),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="xyz"),
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Concat": "final;/files/1",
            })),
        ])
        self.assertEqual(rep2["responses"][-1]["location"], "/files/2")

    def test_empty_final_descriptor_is_400(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Concat": "final;"})),
        ])
        self.assertEqual(rep["responses"][0]["status"], 400)

    def test_concatenated_total_over_max_size_is_413(self):
        rep = run_case(self._two_partials() + [
            make_request("POST", "/files", at=3, hdrs=headers(**{
                "Upload-Concat": "final;/files/1 /files/2",
            })),
        ], server={"max_size": 5, "expiration": None})
        self.assertEqual(rep["responses"][-1]["status"], 413)
        self.assertEqual([u["id"] for u in rep["uploads"]], ["/files/1", "/files/2"])

class SizeAndContentTypeTest(unittest.TestCase):
    def test_patch_without_content_type_is_415(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "3"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{"Upload-Offset": "0"}),
                         body="abc"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 415)

    def test_patch_with_wrong_content_type_is_415(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "3"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "text/plain", "Upload-Offset": "0",
            }), body="abc"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 415)
        self.assertEqual(rep["uploads"][0]["offset"], 0)

    def test_post_with_body_but_wrong_content_type_is_415(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{
                "Upload-Length": "3", "Content-Type": "text/plain",
            }), body="abc"),
        ])
        self.assertEqual(rep["responses"][0]["status"], 415)
        self.assertEqual(rep["uploads"], [])

    def test_patch_exceeding_declared_length_is_413(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "3"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="abcd"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 413)
        self.assertEqual(rep["uploads"][0]["offset"], 0)

    def test_create_over_max_size_is_413_and_does_not_consume_id(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "100"})),
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "5"})),
        ], server={"max_size": 64, "expiration": None})
        self.assertEqual([r["status"] for r in rep["responses"]], [413, 201])
        self.assertEqual(rep["responses"][1]["location"], "/files/1")

    def test_offsets_count_utf8_bytes(self):
        body = "季度"  # 6 UTF-8 bytes, 2 characters
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Defer-Length": "1"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body=body),
        ])
        self.assertEqual(rep["responses"][1]["offset"], 6)
        self.assertEqual(rep["uploads"][0]["data"], "季度")


class MethodOverrideTest(unittest.TestCase):
    def test_post_override_head(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "4"})),
            make_request("POST", "/files/1", hdrs=headers(**{
                "X-HTTP-Method-Override": "HEAD",
            })),
        ])
        self.assertEqual(rep["responses"][1]["status"], 200)
        self.assertEqual(rep["responses"][1]["offset"], 0)
        self.assertEqual(rep["responses"][1]["length"], 4)

    def test_post_override_delete_removes_upload(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "4"})),
            make_request("POST", "/files/1", hdrs=headers(**{
                "X-HTTP-Method-Override": "DELETE",
            })),
            make_request("HEAD", "/files/1", hdrs=headers()),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 204, 404])
        self.assertEqual(rep["uploads"], [])


class DeleteAndIdSequenceTest(unittest.TestCase):
    def test_delete_success_then_404(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "1"})),
            make_request("DELETE", "/files/1", hdrs=headers()),
            make_request("HEAD", "/files/1", hdrs=headers()),
        ])
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 204, 404])
        self.assertEqual(rep["uploads"], [])

    def test_ids_are_monotonic_after_delete(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "1"})),
            make_request("DELETE", "/files/1", hdrs=headers()),
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "1"})),
        ])
        self.assertEqual(rep["responses"][2]["location"], "/files/2")
        self.assertEqual([u["id"] for u in rep["uploads"]], ["/files/2"])


class ErrorPrecedenceTest(unittest.TestCase):
    def test_content_type_precedes_offset_error(self):
        rep = run_case([
            make_request("POST", "/files", hdrs=headers(**{"Upload-Length": "3"})),
            make_request("PATCH", "/files/1", hdrs=headers(**{
                "Content-Type": "text/plain", "Upload-Offset": "not-an-int",
            }), body="abc"),
        ])
        self.assertEqual(rep["responses"][1]["status"], 415)

    def test_expiration_precedes_lock(self):
        rep = run_case([
            make_request("POST", "/files", at=0, hdrs=headers(**{"Upload-Length": "10"})),
            make_request("PATCH", "/files/1", at=0, hold=100, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "0",
            }), body="a"),
            make_request("PATCH", "/files/1", at=10, hdrs=headers(**{
                "Content-Type": "application/offset+octet-stream",
                "Upload-Offset": "1",
            }), body="b"),
        ], server={"max_size": 1024, "expiration": 5})
        # at=10 is past expiry (0+5) and inside the hold [0,100); 410 wins.
        self.assertEqual(rep["responses"][2]["status"], 410)
        self.assertEqual(rep["uploads"][0]["offset"], 1)

    def test_tus_version_precedes_routing(self):
        rep = run_case([
            make_request("PATCH", "/files/missing", hdrs={}, body="x"),
        ])
        self.assertEqual(rep["responses"][0]["status"], 412)


class SchemaValidationTest(unittest.TestCase):
    def test_invalid_server_config(self):
        for server in (
            {"max_size": 0},
            {"max_size": -1},
            {"max_size": "64"},
            {"expiration": 0},
            {"expiration": -3},
            {"expiration": "600"},
        ):
            with self.subTest(server=server):
                with self.assertRaises(CaseError):
                    evaluate_case({"name": "bad-server", "server": server, "requests": [
                        make_request("OPTIONS", "/files")]})

    def test_decreasing_at_rejected(self):
        with self.assertRaises(CaseError):
            run_case([
                make_request("POST", "/files", at=5, hdrs=headers(**{"Upload-Length": "1"})),
                make_request("HEAD", "/files/1", at=4, hdrs=headers()),
            ])

    def test_negative_at_rejected(self):
        with self.assertRaises(CaseError):
            run_case([make_request("HEAD", "/files", at=-1, hdrs=headers())])

    def test_non_string_header_value_rejected(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "bad-headers", "requests": [
                {"at": 0, "method": "GET", "path": "/files",
                 "headers": {"Tus-Resumable": 1}}]})

    def test_cli_reports_schema_error_and_exit_1(self):
        bad = ROOT / "tmp_bad_case.json"
        try:
            bad.write_text(json.dumps({"name": "x", "requests": []}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", "tusupload_check.py", str(bad)],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 1)
            reports = json.loads(proc.stdout)
            self.assertFalse(reports[0]["valid"])
            self.assertIsNone(reports[0]["responses"])
        finally:
            bad.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
