import binascii, json, os, struct, subprocess, sys, tempfile, unittest
from pathlib import Path

HDR = b'IDX3\x00\x01\r\n'
FOOT_MAGIC = b'3XDI'
DESC = 28
FOOT = 40

def crc32(b):
    return binascii.crc32(b) & 0xFFFFFFFF

def vi(v):
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)

def entry(shared, suffix, val):
    if isinstance(suffix, str): suffix = suffix.encode()
    if isinstance(val, str): val = val.encode()
    return vi(shared) + vi(len(suffix)) + vi(len(val)) + suffix + val

def lz_lit(b):
    assert 1 <= len(b) <= 128
    return bytes([len(b) - 1]) + b

def lz_copy(dist, length):
    assert 1 <= dist <= 65535 and 3 <= length <= 130
    return bytes([0x80 | (length - 3)]) + struct.pack('<H', dist)

def build_container(blocks, total_keys=None, fix_crc=True, fix_dir_crc=True, bloom=None):
    # blocks: list of dict(payload, uncomp_len, codec, entry_count)
    out = bytearray(HDR)
    descs = bytearray()
    offsets = []
    for blk in blocks:
        payload = blk['payload']
        off = len(out)
        offsets.append(off)
        out += payload
        crc = crc32(payload) if fix_crc else blk.get('crc', 0)
        d = struct.pack('<QII', off, len(payload), blk['uncomp_len'])
        d += bytes([blk.get('codec', 0), blk.get('flags', 0)]) + struct.pack('<H', blk.get('reserved', 0))
        d += struct.pack('<II', crc, blk['entry_count'])
        assert len(d) == DESC
        descs += d
    bloom_off = 0
    if bloom is not None:
        bloom_off = len(out)
        out += bloom
    dir_off = len(out)
    body = bytes(descs)
    dcrc = crc32(body) if fix_dir_crc else 0xDEADBEEF
    out += body + struct.pack('<I', dcrc)
    n = len(blocks)
    tk = sum(b['entry_count'] for b in blocks) if total_keys is None else total_keys
    foot = struct.pack('<QII', dir_off, len(body) + 4, n) + struct.pack('<Q', tk)
    foot += struct.pack('<QI', bloom_off, len(bloom) if bloom is not None else 0)
    foot += FOOT_MAGIC
    assert len(foot) == FOOT
    out += foot
    return bytes(out), offsets, dir_off

def raw_block(entries, mutate=None):
    p = b''.join(entries)
    if mutate: p = mutate(p)
    return dict(payload=p, uncomp_len=len(p), codec=0, entry_count=len(entries))

def make_bloom(bit_count, bits, bad_crc=False):
    body = struct.pack('<I', bit_count) + bits
    c = crc32(body) ^ (0x01010101 if bad_crc else 0)
    return body + struct.pack('<I', c)

class FuzzTest(unittest.TestCase):
    def setUp(self):
        import shutil
        self.td = os.path.join(os.getcwd(), '.tmp', 'fuzz')
        shutil.rmtree(self.td, ignore_errors=True)
        os.makedirs(self.td, exist_ok=True)
        self.path = Path(self.td) / 'f.idx3'
        self.bin = os.environ.get('PACKIDX_BIN', './packidx')

    def expect(self, data, code):
        self.path.write_bytes(data)
        r = subprocess.run([self.bin, 'scan', str(self.path)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, (code, r.stdout, r.stderr))
        try:
            j = json.loads(r.stdout)
        except Exception:
            self.fail('non-json output: ' + r.stdout + r.stderr)
        self.assertFalse(j['ok'])
        self.assertEqual(j['error'], code, r.stdout)

    def expect_ok(self, data):
        self.path.write_bytes(data)
        r = subprocess.run([self.bin, 'scan', str(self.path)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_01_bad_magic(self):
        d, _, _ = build_container([raw_block([entry(0, 'a', 'v')])])
        self.expect(b'NOPE0000' + d[8:], 'BAD_MAGIC')

    def test_02_short_file(self):
        self.expect(HDR, 'BAD_FOOTER')
        self.expect(b'', 'BAD_MAGIC')
        self.expect(HDR + b'123', 'BAD_FOOTER')

    def test_03_bad_footer_magic(self):
        d, _, _ = build_container([raw_block([entry(0, 'a', 'v')])])
        self.expect(d[:-4] + b'XXXX', 'BAD_FOOTER')

    def test_04_bad_dir_len(self):
        d, _, _ = build_container([raw_block([entry(0, 'a', 'v')])])
        d = bytearray(d)
        d[-28] = 99
        self.expect(bytes(d), 'BAD_FOOTER')

    def test_05_block_count_too_big(self):
        d, _, _ = build_container([raw_block([entry(0, 'a', 'v')])])
        d = bytearray(d)
        struct.pack_into('<I', d, len(d) - FOOT + 12, 70000)
        self.expect(bytes(d), 'BAD_FOOTER')

    def test_06_dir_out_of_range(self):
        d, _, _ = build_container([raw_block([entry(0, 'a', 'v')])])
        d = bytearray(d)
        struct.pack_into('<Q', d, len(d) - FOOT, 999999)
        self.expect(bytes(d), 'BAD_FOOTER')

    def test_07_dir_crc_bad(self):
        d, _, _ = build_container([raw_block([entry(0, 'a', 'v')])], fix_dir_crc=False)
        self.expect(d, 'BAD_CRC')

    def test_08_dir_corrupt_desc(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, offs, dir_off = build_container([blk])
        d = bytearray(d)
        d[dir_off + 8] ^= 0xFF  # mutate descriptor byte
        dc = crc32(bytes(d[dir_off:dir_off + DESC]))
        struct.pack_into('<I', d, dir_off + DESC, dc)  # valid dir CRC hides CRC path
        self.expect(bytes(d), 'BAD_BLOCK')
    def test_09_unknown_codec(self):
        blk = raw_block([entry(0, 'a', 'v')])
        blk['codec'] = 7
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_BLOCK')

    def test_10_nonzero_flags(self):
        blk = raw_block([entry(0, 'a', 'v')]); blk['flags'] = 1
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_BLOCK')

    def test_11_nonzero_reserved(self):
        blk = raw_block([entry(0, 'a', 'v')]); blk['reserved'] = 0x0102
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_BLOCK')

    def test_12_raw_len_mismatch(self):
        blk = raw_block([entry(0, 'a', 'v')]); blk['uncomp_len'] += 1
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_BLOCK')

    def test_13_block_crc_bad(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, _, _ = build_container([blk], fix_crc=False)
        self.expect(d, 'BAD_CRC')

    def test_14_bad_count(self):
        blk = raw_block([entry(0, 'a', 'v'), entry(1, 'b', 'w')])
        d, _, _ = build_container([blk], total_keys=99)
        self.expect(d, 'BAD_COUNT')

    def test_15_bomb_per_block(self):
        blk = dict(payload=b'x', uncomp_len=17 << 20, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BOMB_LIMIT')

    def test_16_bomb_total(self):
        b1 = dict(payload=b'x', uncomp_len=33 << 20, codec=1, entry_count=0)
        b2 = dict(payload=b'y', uncomp_len=33 << 20, codec=1, entry_count=0)
        d, _, _ = build_container([b1, b2])
        self.expect(d, 'BOMB_LIMIT')

    def test_17_offset_beyond_dir(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, _, dir_off = build_container([blk])
        d = bytearray(d)
        struct.pack_into('<Q', d, dir_off, dir_off)
        dc = crc32(bytes(d[dir_off:dir_off + DESC]))
        struct.pack_into('<I', d, dir_off + DESC, dc)
        self.expect(bytes(d), 'BAD_OFFSET')

    def test_18_offset_overlap(self):
        b1 = raw_block([entry(0, 'a', 'v')])
        b2 = raw_block([entry(0, 'z', 'w')])
        d, offs, dir_off = build_container([b1, b2])
        d = bytearray(d)
        struct.pack_into('<Q', d, dir_off + DESC, offs[0])
        body = bytes(d[dir_off:dir_off + 2 * DESC])
        struct.pack_into('<I', d, dir_off + 2 * DESC, crc32(body))
        self.expect(bytes(d), 'BAD_OFFSET')

    def test_19_offset_before_header(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, _, dir_off = build_container([blk])
        d = bytearray(d)
        struct.pack_into('<Q', d, dir_off, 4)
        dc = crc32(bytes(d[dir_off:dir_off + DESC]))
        struct.pack_into('<I', d, dir_off + DESC, dc)
        self.expect(bytes(d), 'BAD_OFFSET')
    def test_20_bloom_offset_nonzero_when_len_zero(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, _, _ = build_container([blk])
        d = bytearray(d)
        struct.pack_into('<Q', d, len(d) - FOOT + 24, 1234)
        self.expect(bytes(d), 'BAD_BLOOM')

    def test_21_bloom_bad_struct(self):
        blk = raw_block([entry(0, 'a', 'v')])
        bloom = make_bloom(8, b'\x00')
        d, _, _ = build_container([blk], bloom=bloom + b'XX')
        self.expect(d, 'BAD_BLOOM')

    def test_22_bloom_zero_bitcount(self):
        blk = raw_block([entry(0, 'a', 'v')])
        bloom = make_bloom(0, b'')
        d, _, _ = build_container([blk], bloom=bloom)
        self.expect(d, 'BAD_BLOOM')

    def test_23_bloom_crc_bad(self):
        blk = raw_block([entry(0, 'a', 'v')])
        bloom = make_bloom(16, b'\x00\x00', bad_crc=True)
        d, _, _ = build_container([blk], bloom=bloom)
        self.expect(d, 'BAD_CRC')

    def test_24_bloom_overlaps_block(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, offs, dir_off = build_container([blk])
        bloom = make_bloom(16, b'\x00\x00')
        d2 = bytearray(d[:dir_off] + bloom + d[dir_off:])
        shift = len(bloom)
        struct.pack_into('<Q', d2, len(d2) - FOOT, dir_off + shift)
        struct.pack_into('<QI', d2, len(d2) - FOOT + 24, offs[0], len(bloom))
        self.expect(bytes(d2), 'BAD_BLOOM')

    def test_25_bloom_too_large(self):
        blk = raw_block([entry(0, 'a', 'v')])
        big = b'B' * (1 << 20)
        d, _, _ = build_container([blk], bloom=big)
        d = bytearray(d)
        struct.pack_into('<I', d, len(d) - FOOT + 32, (1 << 20) + 8)
        self.expect(bytes(d), 'BAD_BLOOM')

    def test_26_lz_dist_zero(self):
        bad = lz_lit(b'abc') + bytes([0x80]) + struct.pack('<H', 0)
        blk = dict(payload=bad, uncomp_len=6, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_COMPRESS')

    def test_27_lz_dist_beyond_dp(self):
        bad = lz_lit(b'ab') + bytes([0x80]) + struct.pack('<H', 100)
        blk = dict(payload=bad, uncomp_len=5, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_COMPRESS')

    def test_28_lz_output_overrun(self):
        bad = lz_lit(b'abc') + lz_copy(1, 10)
        blk = dict(payload=bad, uncomp_len=6, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_COMPRESS')

    def test_29_lz_truncated_literal(self):
        bad = bytes([0x05]) + b'ab'
        blk = dict(payload=bad, uncomp_len=6, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')

    def test_30_lz_truncated_dist(self):
        bad = lz_lit(b'ab') + bytes([0x80, 0x01])
        blk = dict(payload=bad, uncomp_len=5, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')

    def test_31_lz_under_produced(self):
        ok = lz_lit(b'abc') + lz_copy(1, 3)
        blk = dict(payload=ok, uncomp_len=99, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_COMPRESS')
    def test_32_varint_six_bytes(self):
        p = b'\x80\x80\x80\x80\x80\x00'
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_VARINT')

    def test_33_varint_u32_overflow(self):
        p = b'\xff\xff\xff\xff\x10'
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_VARINT')

    def test_34_varint_truncated(self):
        p = b'\x80'
        blk = dict(payload=p, uncomp_len=1, codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')

    def test_35_first_shared_nonzero(self):
        p = entry(1, 'a', 'v')
        d, _, _ = build_container([raw_block([p])])
        self.expect(d, 'BAD_PREFIX')

    def test_36_shared_exceeds_prev(self):
        e1 = entry(0, 'ab', 'v')
        e2 = vi(5) + vi(1) + vi(1) + b'c' + b'z'
        d, _, _ = build_container([raw_block([e1, e2])])
        self.expect(d, 'BAD_PREFIX')

    def test_37_empty_key(self):
        p = entry(0, b'', 'v')
        d, _, _ = build_container([raw_block([p])])
        self.expect(d, 'BAD_KEY')

    def test_38_key_too_long(self):
        big = b'k' * (65536 + 1)
        p = vi(0) + vi(len(big)) + vi(0) + big
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_KEY')

    def test_39_duplicate_key(self):
        e1 = entry(0, 'k', 'v1')
        e2 = entry(1, '', 'v2')
        d, _, _ = build_container([raw_block([e1, e2])])
        self.expect(d, 'BAD_ORDER')

    def test_40_reverse_order(self):
        e1 = entry(0, 'z', '1')
        e2 = entry(0, 'a', '2')
        d, _, _ = build_container([raw_block([e1, e2])])
        self.expect(d, 'BAD_ORDER')

    def test_41_cross_block_reverse(self):
        b1 = raw_block([entry(0, 'm', '1')])
        b2 = raw_block([entry(0, 'a', '2')])
        d, _, _ = build_container([b1, b2])
        self.expect(d, 'BAD_ORDER')

    def test_42_cross_block_duplicate(self):
        b1 = raw_block([entry(0, 'k', '1')])
        b2 = raw_block([entry(0, 'k', '2')])
        d, _, _ = build_container([b1, b2])
        self.expect(d, 'BAD_ORDER')

    def test_43_trailing_bytes(self):
        p = entry(0, 'a', 'v') + b'GARBAGE'
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRAILING_BYTES')

    def test_44_suffix_truncated(self):
        p = vi(0) + vi(10) + vi(0) + b'abc'
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')

    def test_45_value_truncated(self):
        p = vi(0) + vi(1) + vi(10) + b'a' + b'v'
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')
    def test_46_valid_lz_overlapping(self):
        # one entry whose payload exercises an overlapping back copy
        raw = entry(0, 'abc' + 'bc' * 5, 'v')
        comp = lz_lit(raw[:3]) + lz_copy(2, 10) + lz_lit(raw[13:])
        blk = dict(payload=comp, uncomp_len=len(raw), codec=1, entry_count=1)
        d, _, _ = build_container([blk])
        j = self.expect_ok(d)
        self.assertEqual(j['keys'], 1)

    def test_47_valid_lz_entries_roundtrip(self):
        # strictly increasing keys exercising shared-prefix reconstruction
        e = [entry(0, 'apple', '1'), entry(4, 'ication', '2'), entry(0, 'banana', '3')]
        raw = b''.join(e)
        assert b'apple' < b'application' < b'banana'
        lit = lz_lit(raw)
        blk = dict(payload=lit, uncomp_len=len(raw), codec=1, entry_count=3)
        d, _, _ = build_container([blk])
        j = self.expect_ok(d)
        self.assertEqual(j['keys'], 3)

    def test_48_valid_bloom(self):
        blk = raw_block([entry(0, 'a', 'v'), entry(1, 'b', 'w')])
        bloom = make_bloom(16, b'\x0f\x00')
        d, _, _ = build_container([blk], bloom=bloom)
        j = self.expect_ok(d)
        self.assertEqual(j['keys'], 2)

    def test_49_valid_multi_block(self):
        b1 = raw_block([entry(0, 'a/1', 'v'), entry(2, '2', 'w')])
        b2 = raw_block([entry(0, 'm/1', 'x'), entry(2, '9', 'y')])
        d, _, _ = build_container([b1, b2])
        j = self.expect_ok(d)
        self.assertEqual((j['blocks'], j['keys']), (2, 4))

    def test_50_valid_empty_index(self):
        d, _, _ = build_container([])
        j = self.expect_ok(d)
        self.assertEqual(j['keys'], 0)

    def test_51_empty_block_with_entries(self):
        blk = dict(payload=b'', uncomp_len=0, codec=0, entry_count=1)
        d, _, _ = build_container([blk], total_keys=1)
        self.expect(d, 'TRUNCATED')

    def test_52_lz_max_len_copy(self):
        raw = b'ab' + b'ab' * 65  # 132 bytes
        assert len(raw) == 132
        comp = lz_lit(b'ab') + lz_copy(2, 130)
        blk = dict(payload=comp, uncomp_len=132, codec=1,
                   entry_count=0)
        d, _, _ = build_container([blk])
        # decompression succeeds but no entries consume the bytes
        self.expect(d, 'TRAILING_BYTES')

    def test_53_lz_len_over_max_encoded(self):
        ctrl = 0x80 | 127
        bad = lz_lit(b'ab') + bytes([ctrl]) + struct.pack('<H', 2)
        blk = dict(payload=bad, uncomp_len=200, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_COMPRESS')

    def test_54_footer_dir_inside_header(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, _, _ = build_container([blk])
        d = bytearray(d)
        struct.pack_into('<Q', d, len(d) - FOOT, 2)
        self.expect(bytes(d), 'BAD_FOOTER')

    def test_55_block_count_zero_but_total_keys(self):
        blk = raw_block([entry(0, 'a', 'v')])
        d, _, _ = build_container([blk])
        d = bytearray(d)
        # footer claims 0 blocks: dir_len must equal 4; stale directory CRC fails first
        struct.pack_into('<I', d, len(d) - FOOT + 12, 0)
        struct.pack_into('<I', d, len(d) - FOOT + 8, 4)
        self.expect(bytes(d), 'BAD_CRC')
    def test_56_dist_max_ok(self):
        prefix = lz_lit(b'A' * 128)
        more = lz_lit(b'B' * 64)
        cp = lz_copy(65535, 3)
        comp = prefix + more + cp
        blk = dict(payload=comp, uncomp_len=195, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_COMPRESS')

    def test_57_unknown_codec_2(self):
        blk = raw_block([entry(0, 'a', 'v')]); blk['codec'] = 255
        d, _, _ = build_container([blk])
        self.expect(d, 'BAD_BLOCK')

    def test_58_comp_len_zero_lz(self):
        blk = dict(payload=b'', uncomp_len=0, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect_ok(d)

    def test_59_lz_garbage_after_full_output(self):
        # literal ctrl 0x00 needs 1 following byte; none left -> early EOF
        comp = lz_lit(b'abc') + b'\x00'
        blk = dict(payload=comp, uncomp_len=4, codec=1, entry_count=0)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')

    def test_60_order_prefix_then_shorter(self):
        e1 = entry(0, 'abcd', '1')
        e2 = vi(3) + vi(0) + vi(1) + b'z'
        d, _, _ = build_container([raw_block([e1, e2])])
        self.expect(d, 'BAD_ORDER')

    def test_61_varint_5byte_ok_then_trunc(self):
        p = b'\x80\x80\x80\x80\x0f' + b'\x80'
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        self.expect(d, 'TRUNCATED')

    def test_62_bloom_len_mismatch_declared(self):
        blk = raw_block([entry(0, 'a', 'v')])
        bloom = make_bloom(16, b'\x00\x00')
        d, _, _ = build_container([blk], bloom=bloom)
        d = bytearray(d)
        struct.pack_into('<I', d, len(d) - FOOT + 32, len(bloom) + 5)
        self.expect(bytes(d), 'BAD_BLOOM')

    def test_63_three_blocks_middle_overlap_first(self):
        bs = [raw_block([entry(0, chr(97 + i), 'v')]) for i in range(3)]
        d, offs, dir_off = build_container(bs)
        d = bytearray(d)
        struct.pack_into('<Q', d, dir_off + 2 * DESC, offs[1] + 1)
        body = bytes(d[dir_off:dir_off + 3 * DESC])
        struct.pack_into('<I', d, dir_off + 3 * DESC, crc32(body))
        self.expect(bytes(d), 'BAD_OFFSET')

    def test_64_key_len_65536_ok(self):
        k = b'k' * 65536
        p = vi(0) + vi(65536) + vi(0) + k
        blk = dict(payload=p, uncomp_len=len(p), codec=0, entry_count=1)
        d, _, _ = build_container([blk])
        j = self.expect_ok(d)
        self.assertEqual(j['keys'], 1)

    def test_65_cross_block_prefix_invalid_ignored(self):
        b1 = raw_block([entry(0, 'zzz', '1')])
        b2 = raw_block([vi(1) + vi(0) + vi(1) + b'v'])
        d, _, _ = build_container([b1, b2], total_keys=2)
        self.expect(d, 'BAD_PREFIX')

if __name__ == '__main__':
    unittest.main(verbosity=2)
