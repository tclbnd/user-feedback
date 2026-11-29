import unittest
import zlib

from pgxkit.pgx import PgxError, parse


class BasicTests(unittest.TestCase):
    def test_unsigned_8bit_ml(self):
        pix = bytes([10, 20, 30, 40])
        out = parse(b"PG ML +8 2 2\n" + pix)
        self.assertEqual(out["picture_crc32"], "%08x" % zlib.crc32(pix))

    def test_bad_header(self):
        with self.assertRaises(PgxError):
            parse(b"NOTPGX 8 2 2\n" + bytes(4))


if __name__ == "__main__":
    unittest.main()
