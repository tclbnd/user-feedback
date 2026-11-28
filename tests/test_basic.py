import unittest

from dockit.osc import CLOCK, DocError, parse


def make(osc_en=0, regs=None, ram_size=0x20000):
    r = bytearray(0xE3)
    r[0xE1] = osc_en
    for k, v in (regs or {}).items():
        r[k] = v
    return b"ES5503DC" + bytes(r) + bytes(ram_size)


class BasicTests(unittest.TestCase):
    def test_reset_state(self):
        out = parse(b"ES5503DC" + bytes(0xE3) + bytes(0x20000))
        self.assertEqual(out["oscillators"], 1)
        self.assertEqual(out["oscs"][0]["stops_at"], 0)

    def test_not_a_snapshot(self):
        with self.assertRaises(DocError):
            parse(b"ES5503DX" + bytes(300))


class HardwareRuleTests(unittest.TestCase):
    def test_oscillator_count_is_register_plus_one(self):
        self.assertEqual(parse(make(osc_en=6))["oscillators"], 7)
        self.assertEqual(parse(make(osc_en=31))["oscillators"], 32)

    def test_output_rate(self):
        out = parse(make(osc_en=31))
        self.assertEqual(out["output_rate"], "%.2f" % (CLOCK / (2 * 34)))

    def test_table_size_is_power_of_two(self):
        out = parse(make(regs={0xC0: 4 << 3}))
        self.assertEqual(out["oscs"][0]["table_size"], 4096)

    def test_bank_selects_second_64k(self):
        out = parse(make(regs={0xC0: 0x40, 0x80: 0x20}))
        self.assertEqual(out["oscs"][0]["table_address"], 0x12000)

    def test_pointer_aligned_to_table_size(self):
        out = parse(make(regs={0xC0: 4 << 3, 0x80: 0x83}))
        self.assertEqual(out["oscs"][0]["table_address"], 0x8000)

    def test_resolution_scales_cycle_hz(self):
        base = parse(make(regs={0x20: 0x01}))["oscs"][0]
        shifted = parse(make(regs={0x20: 0x01, 0xC0: 3}))["oscs"][0]
        self.assertAlmostEqual(
            float(base["cycle_hz"]) / float(shifted["cycle_hz"]), 8.0, places=2)

    def test_modes(self):
        for bits, name in ((0, "free"), (1, "oneshot"), (2, "sync"), (3, "swap")):
            out = parse(make(regs={0xA0: bits << 1}))
            self.assertEqual(out["oscs"][0]["mode"], name)

    def test_samples_are_offset_binary(self):
        ram = bytearray(0x20000)
        ram[0:4] = bytes((0x80, 0xFF, 0x01, 0x00))
        out = parse(b"ES5503DC" + bytes(0xE3) + bytes(ram))
        o = out["oscs"][0]
        self.assertEqual(o["stops_at"], 3)
        self.assertEqual(o["sum"], 0)
        self.assertEqual(o["peak"], 127)


if __name__ == "__main__":
    unittest.main()
