import unittest

from inputs import delta, frame, lines, packet, parse


class CommandTests(unittest.TestCase):
    def expect(self, sample, events, status=0):
        result = parse(sample)
        self.assertEqual((result.returncode, result.stderr), (status, b""))
        self.assertEqual(lines(result.stdout), events)

    def test_empty_input(self):
        self.expect(b"", [])

    def test_plain_delta_and_fin(self):
        self.expect(packet(12, delta('你好🚀 "ok"'), True), [
            {"chan": 12, "type": "text", "text": '你好🚀 "ok"'},
            {"chan": 12, "type": "eof"},
        ])

    def test_artifact_in_one_delta(self):
        self.expect(packet(5, delta('a<artifact id="p" kind="log">hello</artifact>b'), True), [
            {"chan": 5, "type": "text", "text": "a"},
            {"chan": 5, "type": "artifact", "id": "p", "kind": "log",
             "bytes": 5, "hash": "a430d84680aabd0b"},
            {"chan": 5, "type": "text", "text": "b"},
            {"chan": 5, "type": "eof"},
        ])

    def test_rpc_params(self):
        body = b'{ "params": "hello", "type": "rpc", "method": "list" }'
        self.expect(packet(17, frame(body), True), [
            {"chan": 17, "type": "rpc", "method": "list", "params_hash": "dcdd4ba1ec7623eb"},
            {"chan": 17, "type": "eof"},
        ])

    def test_truncated_packet(self):
        self.expect(packet(258, delta("partial"), True)[:-1], [
            {"chan": 258, "type": "error", "code": "ERR_OUTER_TRUNCATED"},
        ], 1)
