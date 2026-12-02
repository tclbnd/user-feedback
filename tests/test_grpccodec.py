import struct
import unittest
from grpccodec import decode_frames, decode_message


class BasicGrpcCodecTests(unittest.TestCase):
    def test_basic_uncompressed_frame(self):
        # field 1 (id=7): 08 07; field 2 (user="ada"): 12 03 61 64 61
        msg = bytes.fromhex("08071203616461")
        wire = struct.pack(">BI", 0, len(msg)) + msg
        schema = {"1": {"name": "id", "type": "int32"}, "2": {"name": "user", "type": "string"}}
        frames = decode_frames(wire, schema=schema)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["fields"], {"id": 7, "user": "ada"})

    def test_scalar_last_one_wins(self):
        # field 1=3 then field 1=9
        msg = bytes.fromhex("08030809")
        schema = {"1": {"name": "count", "type": "int32"}}
        self.assertEqual(decode_message(msg, schema), {"count": 9})


if __name__ == "__main__":
    unittest.main()
