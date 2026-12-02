import io
import json
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

WORK_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORK_ROOT))

from hpackgw import decode_session  # noqa: E402
from hpackgw.codec import (  # noqa: E402
    HpackDecoder,
    HpackError,
    HUFFMAN_DECODER,
    STATIC_TABLE,
    decode_int,
)
import hpack_cli  # noqa: E402

FIXTURES = WORK_ROOT / "fixtures"


def session(payload):
    return decode_session(payload)


def block(hex_str, max_size=4096, frame_limit=None):
    dec = HpackDecoder(max_size)
    return dec.decode_block(bytes.fromhex(hex_str), frame_limit)


class TestSmoke(unittest.TestCase):
    def test_static_indexed_request(self):
        res = decode_session({
            "name": "smoke_static",
            "frames": [{"hex": "828784"}],
        })
        self.assertTrue(res["valid"], res.get("error"))
        self.assertEqual(
            res["frames"][0]["headers"],
            [[":method", "GET"], [":scheme", "https"], [":path", "/"]],
        )

    def test_literal_without_indexing(self):
        res = decode_session({
            "name": "smoke_literal",
            "frames": [{"hex": "04042f617069"}],
        })
        self.assertTrue(res["valid"], res.get("error"))
        self.assertEqual(res["frames"][0]["headers"], [[":path", "/api"]])
        self.assertEqual(res["dynamic_table_size"], 0)


class TestStaticTable(unittest.TestCase):
    def test_full_table_has_61_entries(self):
        self.assertEqual(len(STATIC_TABLE), 61)
        self.assertEqual(STATIC_TABLE[0], (":authority", ""))
        self.assertEqual(STATIC_TABLE[60], ("www-authenticate", ""))
        self.assertEqual(STATIC_TABLE[15], ("accept-encoding", "gzip, deflate"))

    def test_index_61_www_authenticate(self):
        # 0xBD = indexed, prefix-7 index 61.
        frame = block("bd")
        self.assertEqual(frame["headers"], [["www-authenticate", ""]])

    def test_index_16_and_17(self):
        self.assertEqual(block("90")["headers"],
                         [["accept-encoding", "gzip, deflate"]])
        self.assertEqual(block("91")["headers"], [["accept-language", ""]])

    def test_dynamic_index_with_empty_table_rejected(self):
        # 0xBE -> index 62 (first dynamic slot) with an empty table.
        res = session({"frames": [{"hex": "be"}]})
        self.assertFalse(res["valid"])
        self.assertIn("out of range", res["error"])
        self.assertEqual(res["frames"], [])

    def test_index_zero_rejected_for_indexed(self):
        res = session({"frames": [{"hex": "80"}]})
        self.assertFalse(res["valid"])


class TestPrefixIntegers(unittest.TestCase):
    def test_decode_int_standard_and_continuation(self):
        self.assertEqual(decode_int(b"\x82", 0, 7), (2, 1))
        self.assertEqual(decode_int(b"\x1f\x08", 0, 4), (23, 2))
        self.assertEqual(decode_int(b"\x3f\xe1\x01", 0, 5), (256, 3))

    def test_multibyte_4bit_index_never_indexed(self):
        # Fixture frame-2 tail: never-indexed name index 23 (authorization)
        # encoded with a 4-bit prefix overflow, value "secret".
        frame = block("1f0806736563726574")
        self.assertEqual(frame["headers"], [["authorization", "secret"]])
        self.assertEqual(frame["never_indexed"], [0])

    def test_multibyte_5bit_size_update_256(self):
        res = session({
            "max_header_table_size": 256,
            "frames": [{"hex": "3fe10188"}],
        })
        self.assertTrue(res["valid"], res.get("error"))
        self.assertEqual(res["frames"][0]["headers"], [[":status", "200"]])
        self.assertEqual(res["frames"][0]["max_table_size"], 256)

    def test_truncated_continuation_raises(self):
        with self.assertRaises(HpackError):
            decode_int(b"\x3f\x80", 0, 5)
        with self.assertRaises(HpackError):
            decode_int(b"", 0, 5)

    def test_overflow_chain_is_intercepted(self):
        # A terminating-but-huge chain and an unterminated chain must both
        # be rejected rather than loop or blow up.
        with self.assertRaises(HpackError):
            decode_int(b"\x3f" + b"\x80" * 20 + b"\x00", 0, 5)
        res = session({"frames": [{"hex": "3f" + "80" * 40}]})
        self.assertFalse(res["valid"])
        self.assertTrue(res["error"])


class TestHuffman(unittest.TestCase):
    def test_known_rfc_vectors(self):
        dec = HUFFMAN_DECODER.decode
        self.assertEqual(dec(bytes.fromhex("a8eb10649cbf")), b"no-cache")
        self.assertEqual(dec(bytes.fromhex("6402")), b"302")
        self.assertEqual(dec(bytes.fromhex("640eff")), b"307")
        self.assertEqual(dec(bytes.fromhex("aec3771a4b")), b"private")
        self.assertEqual(dec(bytes.fromhex("9bd9ab")), b"gzip")
        self.assertEqual(
            dec(bytes.fromhex(
                "d07abe941054d444a8200595040b8166e082a62d1bff")),
            b"Mon, 21 Oct 2013 20:13:21 GMT",
        )
        self.assertEqual(
            dec(bytes.fromhex("9d29ad171863c78f0b97c8e9ae82ae43d3")),
            b"https://www.example.com",
        )

    def test_huffman_literal_end_to_end(self):
        # 00 01 78 | 82 10 01 : without-indexing name "x", Huffman "200".
        frame = block("000178821001")
        self.assertEqual(frame["headers"], [["x", "200"]])

    def test_bad_padding_rejected(self):
        # 0x18 = code for 'a' (00011) followed by non-ones padding 000.
        res = session({"frames": [{"hex": "0001788118"}]})
        self.assertFalse(res["valid"])
        self.assertIn("padding", res["error"])

    def test_eos_symbol_rejected(self):
        # Huffman payload ffffffff walks into the EOS code (30 one bits).
        res = session({"frames": [{"hex": "00017884ffffffff"}]})
        self.assertFalse(res["valid"])
        self.assertIn("EOS", res["error"])

    def test_truncated_huffman_string_rejected(self):
        res = session({"frames": [{"hex": "0001788210"}]})
        self.assertFalse(res["valid"])


class TestRepresentations(unittest.TestCase):
    def test_literal_incremental_indexing(self):
        # 0x44: incremental, 6-bit index 4 -> :path; value "/api".
        frame = block("44042f617069")
        self.assertEqual(frame["headers"], [[":path", "/api"]])
        self.assertEqual(frame["dynamic_entries"], 1)
        # 32 overhead + len(":path") 5 + len("/api") 4 = 41.
        self.assertEqual(frame["table_size"], 41)

    def test_incremental_with_literal_name(self):
        frame = block("4001610178")  # name "a", value "x"
        self.assertEqual(frame["headers"], [["a", "x"]])
        self.assertEqual(frame["table_size"], 34)
        res = session({"frames": [{"hex": "4001610178"}]})
        self.assertEqual(res["dynamic_table"], [["a", "x"]])
        self.assertEqual(res["dynamic_table_size"], 34)

    def test_literal_without_indexing_not_stored(self):
        frame = block("04042f617069")
        self.assertEqual(frame["headers"], [[":path", "/api"]])
        self.assertEqual(frame["dynamic_entries"], 0)
        self.assertEqual(frame["table_size"], 0)

    def test_never_indexed_marker_and_table_isolation(self):
        frame = block("14042f617069")  # never-indexed name index 4
        self.assertEqual(frame["headers"], [[":path", "/api"]])
        self.assertEqual(frame["never_indexed"], [0])
        self.assertEqual(frame["dynamic_entries"], 0)

    def test_never_indexed_ordinal_in_frame(self):
        # indexed :method GET (header 0), then never-indexed :path /api (1).
        frame = block("8214042f617069")
        self.assertEqual(frame["headers"],
                         [[":method", "GET"], [":path", "/api"]])
        self.assertEqual(frame["never_indexed"], [1])

    def test_never_indexed_does_not_evict_or_insert(self):
        res = session({
            "max_header_table_size": 64,
            "frames": [
                {"hex": "4001610178"},                 # insert a=x (34)
                {"hex": "14042f617069"},               # never :path /api
            ],
        })
        self.assertTrue(res["valid"], res.get("error"))
        self.assertEqual(res["frames"][1]["never_indexed"], [0])
        self.assertEqual(res["dynamic_table"], [["a", "x"]])
        self.assertEqual(res["dynamic_table_size"], 34)


class TestDynamicTableEviction(unittest.TestCase):
    def test_fifo_eviction_with_32_byte_overhead(self):
        # Three 1-char name/value entries, each costing 32+1+1 = 34.
        # Cap 100 holds two (68); inserting the third evicts the oldest "a".
        hex_block = ("4001610178"   # a=x
                     "4001620179"   # b=y
                     "400163017a")  # c=z
        res = session({"max_header_table_size": 100,
                       "frames": [{"hex": hex_block}]})
        self.assertTrue(res["valid"], res.get("error"))
        frame = res["frames"][0]
        self.assertEqual(frame["dynamic_entries"], 2)
        self.assertEqual(frame["table_size"], 68)
        self.assertEqual(res["dynamic_table"], [["c", "z"], ["b", "y"]])
        self.assertEqual(res["dynamic_table_size"], 68)
        self.assertEqual(res["max_table_size"], 100)

    def test_oversized_entry_flushes_table(self):
        # cost = 32 + 1 + 10 = 43 > cap 32: header still decoded, table
        # is emptied and the entry is not inserted.
        res = session({
            "max_header_table_size": 32,
            "frames": [{"hex": "4001610a30313233343536373839"}],
        })
        self.assertTrue(res["valid"], res.get("error"))
        self.assertEqual(res["frames"][0]["headers"],
                         [["a", "0123456789"]])
        self.assertEqual(res["dynamic_table"], [])
        self.assertEqual(res["dynamic_table_size"], 0)

    def test_eviction_across_frames(self):
        res = session({
            "max_header_table_size": 70,
            "frames": [
                {"hex": "4001610178"},  # a=x cost 34
                {"hex": "4001620179"},  # b=y cost 34 -> total 68
                {"hex": "400163017a"},  # c=z cost 34 -> evict a -> 68
            ],
        })
        self.assertTrue(res["valid"], res.get("error"))
        self.assertEqual(res["dynamic_table"], [["c", "z"], ["b", "y"]])


class TestTableSizeUpdate(unittest.TestCase):
    def test_shrink_update_evicts(self):
        dec = HpackDecoder(4096)
        dec.decode_block(bytes.fromhex("4001610178"))  # 34-byte entry
        frame = dec.decode_block(bytes.fromhex("30"))  # size update -> 16
        self.assertEqual(frame["max_table_size"], 16)
        self.assertEqual(frame["table_size"], 0)
        self.assertEqual(frame["dynamic_entries"], 0)

    def test_update_exceeding_limit_rejected(self):
        dec = HpackDecoder(64)
        # 3f 65 decodes to 31 + 101 = 132 > 64.
        with self.assertRaises(HpackError):
            dec.decode_block(bytes.fromhex("3f65"))

    def test_update_must_be_first_in_block(self):
        dec = HpackDecoder(4096)
        with self.assertRaises(HpackError):
            dec.decode_block(bytes.fromhex("8220"))  # indexed then update

    def test_frame_level_limit_is_honored(self):
        hex_block = ("4001610178"
                     "4001620179"
                     "400163017a")
        res = session({
            "max_header_table_size": 4096,
            "frames": [{"max_header_table_size": 100, "hex": hex_block}],
        })
        self.assertTrue(res["valid"], res.get("error"))
        frame = res["frames"][0]
        self.assertEqual(frame["max_table_size"], 100)
        self.assertEqual(frame["table_size"], 68)
        self.assertEqual(res["dynamic_table"], [["c", "z"], ["b", "y"]])
        self.assertEqual(res["max_table_size"], 100)

    def test_invalid_session_isolation_contract(self):
        res = session({"frames": [{"hex": "00"}]})  # truncated value string
        # 0x00 is a valid without-indexing idx 0 but has no name string.
        self.assertFalse(res["valid"])
        self.assertIsNotNone(res["error"])
        self.assertEqual(res["frames"], [])
        self.assertEqual(res["dynamic_table"], [])
        self.assertEqual(res["dynamic_table_size"], 0)
        self.assertEqual(res["max_table_size"], 0)


class TestHuffmanDynamicFlowFixture(unittest.TestCase):
    """End-to-end replay of fixtures/huffman_dynamic_flow.json."""

    @classmethod
    def setUpClass(cls):
        payload = json.loads(
            (FIXTURES / "huffman_dynamic_flow.json").read_text(encoding="utf-8"))
        cls.res = decode_session(payload)

    def test_valid(self):
        self.assertTrue(self.res["valid"], self.res.get("error"))
        self.assertEqual(self.res["name"], "huffman_dynamic_flow")
        self.assertEqual(len(self.res["frames"]), 3)

    def test_frame_one_rfc_c41(self):
        f = self.res["frames"][0]
        self.assertEqual(f["headers"], [
            [":status", "302"],
            ["cache-control", "private"],
            ["date", "Mon, 21 Oct 2013 20:13:21 GMT"],
            ["location", "https://www.example.com"],
        ])
        self.assertEqual(f["never_indexed"], [])
        self.assertEqual(f["table_size"], 222)
        self.assertEqual(f["max_table_size"], 256)
        self.assertEqual(f["dynamic_entries"], 4)

    def test_frame_two_eviction_and_never_indexed(self):
        f = self.res["frames"][1]
        self.assertEqual(f["headers"], [
            [":status", "307"],
            ["cache-control", "private"],
            ["date", "Mon, 21 Oct 2013 20:13:21 GMT"],
            ["location", "https://www.example.com"],
            ["authorization", "secret"],
        ])
        self.assertEqual(f["never_indexed"], [4])
        # Oldest entry (:status 302, 42 bytes) is evicted under the 256 cap.
        self.assertEqual(f["table_size"], 222)
        self.assertEqual(f["dynamic_entries"], 4)

    def test_frame_three_size_update_and_eviction(self):
        f = self.res["frames"][2]
        self.assertEqual(f["headers"], [
            [":status", "200"],
            ["cache-control", "private"],
            ["date", "Mon, 21 Oct 2013 20:13:22 GMT"],
            ["location", "https://www.example.com"],
            ["content-encoding", "gzip"],
            ["set-cookie",
             "foo=ASDJKHQKBZXOQWEOPIUAXQWEOIU; max-age=3600; version=1"],
        ])
        self.assertEqual(f["never_indexed"], [])
        self.assertEqual(f["table_size"], 215)
        self.assertEqual(f["max_table_size"], 256)
        self.assertEqual(f["dynamic_entries"], 3)

    def test_final_dynamic_table_newest_first(self):
        self.assertEqual(self.res["dynamic_table"], [
            ["set-cookie",
             "foo=ASDJKHQKBZXOQWEOPIUAXQWEOIU; max-age=3600; version=1"],
            ["content-encoding", "gzip"],
            ["date", "Mon, 21 Oct 2013 20:13:22 GMT"],
        ])
        self.assertEqual(self.res["dynamic_table_size"], 215)
        self.assertEqual(self.res["max_table_size"], 256)


class TestCli(unittest.TestCase):
    def test_cli_replays_fixture_and_prints_json_array(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = hpack_cli.main([str(FIXTURES / "huffman_dynamic_flow.json")])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertTrue(data[0]["valid"], data[0].get("error"))

    def test_cli_no_args_returns_2(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = hpack_cli.main([])
        self.assertEqual(rc, 2)
        self.assertIn("Usage", err.getvalue())


if __name__ == "__main__":
    unittest.main()

