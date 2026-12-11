// bwtblock — zero-dependency chunked lossless compressor.
//
// Pipeline per block: BWT (SA-IS, linear time) -> MTF -> bijective RLE0
// (RUNA/RUNB) -> adaptive order-0 range coding (Fenwick frequencies).
// Container: .bwtz with per-block CRC32 (see README.md).
//
// All parser/decode paths are bounds-checked; any structural or checksum
// violation produces a CORRUPT status without out-of-bounds access.

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>
#include <vector>

#if defined(__unix__) || defined(__APPLE__)
#include <sys/resource.h>
#endif

namespace {

// ---------------------------------------------------------------------------
// Small-endian integer helpers
// ---------------------------------------------------------------------------
void put_u32(std::string& out, uint32_t v) {
    out.push_back(static_cast<char>(v & 0xFFu));
    out.push_back(static_cast<char>((v >> 8) & 0xFFu));
    out.push_back(static_cast<char>((v >> 16) & 0xFFu));
    out.push_back(static_cast<char>((v >> 24) & 0xFFu));
}

void put_u64(std::string& out, uint64_t v) {
    for (int i = 0; i < 8; ++i) out.push_back(static_cast<char>((v >> (8 * i)) & 0xFFu));
}

bool get_u32(const std::string& in, size_t& pos, uint32_t& v) {
    if (pos + 4 > in.size()) return false;
    v = static_cast<uint32_t>(static_cast<unsigned char>(in[pos])) |
        (static_cast<uint32_t>(static_cast<unsigned char>(in[pos + 1])) << 8) |
        (static_cast<uint32_t>(static_cast<unsigned char>(in[pos + 2])) << 16) |
        (static_cast<uint32_t>(static_cast<unsigned char>(in[pos + 3])) << 24);
    pos += 4;
    return true;
}

bool get_u64(const std::string& in, size_t& pos, uint64_t& v) {
    if (pos + 8 > in.size()) return false;
    v = 0;
    for (int i = 0; i < 8; ++i)
        v |= static_cast<uint64_t>(static_cast<unsigned char>(in[pos + i])) << (8 * i);
    pos += 8;
    return true;
}

bool get_u8(const std::string& in, size_t& pos, uint8_t& v) {
    if (pos + 1 > in.size()) return false;
    v = static_cast<unsigned char>(in[pos]);
    pos += 1;
    return true;
}

// ---------------------------------------------------------------------------
// CRC32 (IEEE 802.3, reflected, poly 0xEDB88320, init/xorout 0xFFFFFFFF)
// ---------------------------------------------------------------------------
uint32_t crc32_update(uint32_t crc, const unsigned char* data, size_t len) {
    static uint32_t table[256];
    static bool ready = false;
    if (!ready) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            table[i] = c;
        }
        ready = true;
    }
    uint32_t c = crc ^ 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) c = table[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

uint32_t crc32_buf(const std::vector<unsigned char>& buf) {
    if (buf.empty()) return 0;
    return crc32_update(0, buf.data(), buf.size());
}

// ---------------------------------------------------------------------------
// SA-IS suffix array (linear time; alphabet = byte values + virtual sentinel)
// Input bytes are mapped onto alphabet [0,255]; sentinel is 256 (unique,
// smallest). Returns SA of length n with SA[0] == n-1 ... caller handles the
// extra sentinel row.
// Reference: Nong, Zhang & Chan (2009), "Two Efficient Algorithms for Linear
// Time Suffix Array Construction".
// ---------------------------------------------------------------------------
// Free-function SA-IS kernel (verified against a brute-force suffix array).
// Integer alphabet; the caller appends a unique smallest sentinel. Type array
// uses 1 = S-type, 0 = L-type.
static void sais_get_counts(const std::vector<int>& s, std::vector<int>& cnt, int K) {
    int maxc = K - 1;
    for (int c : s)
        if (c > maxc) maxc = c;
    cnt.assign(maxc + 1, 0);
    for (int c : s) cnt[c]++;
}

static void sais_get_buckets(const std::vector<int>& cnt, std::vector<int>& bkt, bool end) {
    int sum = 0;
    bkt.resize(cnt.size());
    for (size_t i = 0; i < cnt.size(); ++i) {
        sum += cnt[i];
        bkt[i] = end ? sum : sum - cnt[i];
    }
}

static void sais_place_lms_tail(const std::vector<int>& s, std::vector<int>& SA,
                                const std::vector<int>& cnt,
                                const std::vector<int>& lms) {
    std::vector<int> bkt;
    sais_get_buckets(cnt, bkt, true);
    std::fill(SA.begin(), SA.end(), -1);
    for (int i = static_cast<int>(lms.size()) - 1; i >= 0; --i) {
        int d = lms[i];
        SA[--bkt[s[d]]] = d;
    }
}

static void sais_induce_l(const std::vector<int>& s, std::vector<int>& SA,
                          const std::vector<int>& cnt, const std::vector<char>& t) {
    std::vector<int> bkt;
    sais_get_buckets(cnt, bkt, false);
    int n = static_cast<int>(s.size());
    for (int i = 0; i < n; ++i) {
        if (SA[i] == -1) continue;
        int j = SA[i] - 1;
        if (j >= 0 && t[j] == 0) SA[bkt[s[j]]++] = j;  // L-type predecessor
    }
}

static void sais_induce_s(const std::vector<int>& s, std::vector<int>& SA,
                          const std::vector<int>& cnt, const std::vector<char>& t) {
    std::vector<int> bkt;
    sais_get_buckets(cnt, bkt, true);
    int n = static_cast<int>(s.size());
    for (int i = n - 1; i >= 0; --i) {
        if (SA[i] == -1) continue;
        int j = SA[i] - 1;
        if (j >= 0 && t[j] == 1) SA[--bkt[s[j]]] = j;  // S-type predecessor
    }
}

static void sais_kernel(const std::vector<int>& s, std::vector<int>& SA, int K) {
    int n = static_cast<int>(s.size());
    SA.assign(n, -1);
    if (n == 0) return;
    if (n == 1) { SA[0] = 0; return; }
    if (n == 2) {
        if (s[0] < s[1]) { SA[0] = 0; SA[1] = 1; }
        else { SA[0] = 1; SA[1] = 0; }
        return;
    }

    std::vector<char> t(n, 1);  // 1 = S-type, 0 = L-type
    t[n - 1] = 1;
    for (int i = n - 2; i >= 0; --i) {
        if (s[i] < s[i + 1]) t[i] = 1;
        else if (s[i] > s[i + 1]) t[i] = 0;
        else t[i] = t[i + 1];
    }
    auto is_lms = [&](int i) { return i > 0 && t[i] == 1 && t[i - 1] == 0; };

    std::vector<int> lms;
    lms.reserve(n / 2 + 1);
    for (int i = 1; i < n; ++i)
        if (is_lms(i)) lms.push_back(i);

    std::vector<int> cnt;
    sais_get_counts(s, cnt, K);

    // Stage 1: seed LMS at bucket tails, induce L then S.
    sais_place_lms_tail(s, SA, cnt, lms);
    sais_induce_l(s, SA, cnt, t);
    sais_induce_s(s, SA, cnt, t);

    // Compact the now-sorted LMS suffixes.
    std::vector<int> sorted_lms;
    sorted_lms.reserve(lms.size());
    for (int d : SA)
        if (d >= 0 && is_lms(d)) sorted_lms.push_back(d);

    // Name LMS substrings.
    std::vector<int> name_of(n, -1);
    int cur = 0;
    int prev = -1;
    for (int d : sorted_lms) {
        bool diff = false;
        if (prev == -1) {
            diff = true;
        } else {
            for (int a = 0;; ++a) {
                bool x = is_lms(d + a);
                bool y = is_lms(prev + a);
                if (s[d + a] != s[prev + a] || t[d + a] != t[prev + a]) {
                    diff = true;
                    break;
                }
                if (a > 0 && (x || y)) { diff = !(x && y); break; }
            }
        }
        if (diff) { ++cur; prev = d; }
        name_of[d] = cur - 1;
    }

    std::vector<int> s1;
    s1.reserve(lms.size());
    for (int d : lms) s1.push_back(name_of[d]);

    int n1 = static_cast<int>(lms.size());
    std::vector<int> SA1;
    if (cur < n1) {
        sais_kernel(s1, SA1, cur);  // reduced problem, alphabet 0..cur-1
    } else {
        SA1.assign(n1, -1);
        for (int i = 0; i < n1; ++i) SA1[s1[i]] = i;
    }

    // Stage 2: seed the sorted LMS at bucket tails and re-induce.
    std::vector<int> ordered_lms(n1);
    for (int i = 0; i < n1; ++i) ordered_lms[i] = lms[SA1[i]];
    sais_place_lms_tail(s, SA, cnt, ordered_lms);
    sais_induce_l(s, SA, cnt, t);
    sais_induce_s(s, SA, cnt, t);
}

class Sais {
public:
    // Returns the rotation order of n bytes via the doubled-string trick:
    // the SA of (data+data) restricted to starting positions < n orders the
    // fixed-length rotations exactly, which is what the sentinel-free BWT
    // needs. A plain suffix array of data alone differs for bordered strings.
    static std::vector<int> build_rotation(const unsigned char* data, int n) {
        int dlen = 2 * n;
        std::vector<int> s(dlen + 1);
        for (int i = 0; i < dlen; ++i) s[i] = static_cast<int>(data[i % n]) + 1;  // 1..256
        s[dlen] = 0;  // unique smallest sentinel
        std::vector<int> dsa;
        sais_kernel(s, dsa, 257);
        dsa.erase(dsa.begin());  // drop the sentinel row
        std::vector<int> rot;
        rot.reserve(n);
        for (int p : dsa)
            if (p < n) rot.push_back(p);
        return rot;
    }
};

// ---------------------------------------------------------------------------
// Burrows-Wheeler Transform
// ---------------------------------------------------------------------------
struct BwtResult {
    std::vector<unsigned char> lf;  // last column
    int primary;                    // row whose rotation is the original
};

BwtResult bwt_forward(const unsigned char* data, int n) {
    std::vector<int> rot = Sais::build_rotation(data, n);
    BwtResult r;
    r.lf.resize(n);
    r.primary = -1;
    for (int i = 0; i < n; ++i) {
        int p = rot[i];
        if (p == 0) {
            r.primary = i;
            r.lf[i] = data[n - 1];
        } else {
            r.lf[i] = data[p - 1];
        }
    }
    return r;
}

// Inverse BWT. Returns false on structural inconsistency.
// lf is the last column L; primary is the row whose rotation is the original
// string. Standard reconstruction: walk the LF permutation from the primary
// row and place each current row's L-column character from the end backwards.
bool bwt_inverse(const std::vector<unsigned char>& lf, int primary,
                 std::vector<unsigned char>& out) {
    int n = static_cast<int>(lf.size());
    if (n <= 0 || primary < 0 || primary >= n) return false;
    std::vector<int> count(256, 0);
    for (unsigned char c : lf) ++count[c];
    int sum = 0;
    for (int i = 0; i < 256; ++i) { int t = count[i]; count[i] = sum; sum += t; }
    // LF[i] = C[L[i]] + Occ(L[i], i).
    std::vector<int> lf_map(n);
    std::vector<int> seen(256, 0);
    for (int i = 0; i < n; ++i) {
        unsigned char c = lf[i];
        lf_map[i] = count[c] + seen[c];
        ++seen[c];
    }
    out.resize(n);
    int row = primary;
    for (int i = n - 1; i >= 0; --i) {
        if (row < 0 || row >= n) return false;
        out[i] = lf[row];
        row = lf_map[row];
    }
    return true;
}

// ---------------------------------------------------------------------------
// Move-To-Front
// ---------------------------------------------------------------------------
std::vector<unsigned char> mtf_forward(const std::vector<unsigned char>& in) {
    unsigned char table[256];
    for (int i = 0; i < 256; ++i) table[i] = static_cast<unsigned char>(i);
    std::vector<unsigned char> out;
    out.reserve(in.size());
    for (unsigned char c : in) {
        int idx = 0;
        while (table[idx] != c) ++idx;
        out.push_back(static_cast<unsigned char>(idx));
        if (idx != 0) {
            for (int i = idx; i > 0; --i) table[i] = table[i - 1];
            table[0] = c;
        }
    }
    return out;
}

bool mtf_inverse(const std::vector<unsigned char>& in, std::vector<unsigned char>& out) {
    unsigned char table[256];
    for (int i = 0; i < 256; ++i) table[i] = static_cast<unsigned char>(i);
    out.resize(in.size());
    for (size_t i = 0; i < in.size(); ++i) {
        unsigned idx = in[i];
        if (idx > 255) return false;
        unsigned char c = table[idx];
        out[i] = c;
        if (idx != 0) {
            for (unsigned k = idx; k > 0; --k) table[k] = table[k - 1];
            table[0] = c;
        }
    }
    return true;
}

// ---------------------------------------------------------------------------
// Bijective RLE0 over the MTF stream.
//   A run of k >= 1 zero bytes is emitted as the bijective base-2 digits of
//   k: RUNA(=256) for digit 1, RUNB(=257) for digit 2, least significant
//   first. A non-zero MTF value v is emitted as symbol v (1..255).
// Symbol 0 never occurs in the RLE0 alphabet, so it is used as EOS marker.
// ---------------------------------------------------------------------------
constexpr int SYM_RUNA = 256;
constexpr int SYM_RUNB = 257;
constexpr int NSYM = 258;
constexpr int SYM_EOS = 0;

std::vector<int> rle0_encode(const std::vector<unsigned char>& in) {
    std::vector<int> out;
    out.reserve(in.size() + in.size() / 64 + 1);
    size_t i = 0;
    while (i < in.size()) {
        if (in[i] != 0) {
            out.push_back(in[i]);
            ++i;
            continue;
        }
        size_t k = 0;
        while (i < in.size() && in[i] == 0) { ++k; ++i; }
        // Bijective base-2 representation of k (digits 1=RUNA, 2=RUNB).
        uint64_t x = k;
        do {
            --x;
            unsigned d = static_cast<unsigned>(x & 1u);  // 0 or 1
            out.push_back(d == 0 ? SYM_RUNA : SYM_RUNB);
            x >>= 1;
        } while (x != 0);
    }
    return out;
}

// ---------------------------------------------------------------------------
// Adaptive range coder (Subbotin/Schindler style, byte-wise, 64-bit low).
// Frequencies are maintained in a Fenwick tree over NSYM symbols.
// ---------------------------------------------------------------------------
constexpr uint32_t RC_TOP = 1u << 24;
constexpr uint32_t FREQ_MAX = 1u << 14;

struct RangeModel {
    int n;
    std::vector<int> bit;  // Fenwick tree, 1-based
    int total;

    explicit RangeModel(int symbols) : n(symbols), bit(symbols + 1, 0), total(0) {
        for (int s = 0; s < n; ++s) add(s, 1);
    }

    void add(int s, int delta) {
        for (int x = s + 1; x <= n; x += x & -x) bit[x] += delta;
        total += delta;
    }

    int prefix(int s) const {  // sum of freqs [0..s)
        int a = 0;
        for (int x = s; x > 0; x -= x & -x) a += bit[x];
        return a;
    }

    int freq(int s) const { return prefix(s + 1) - prefix(s); }

    // Locate symbol whose cumulative interval contains value v; sets cum_low.
    int locate(int v, int& cum_low) const {
        int x = 0;
        int step = 1;
        while (step << 1 <= n) step <<= 1;
        int acc = 0;
        for (; step > 0; step >>= 1) {
            int nx = x + step;
            if (nx <= n && acc + bit[nx] <= v) {
                x = nx;
                acc += bit[nx];
            }
        }
        cum_low = acc;
        return x;  // 0-based symbol index
    }

    void bump(int s) {
        add(s, 1);
        if (total >= static_cast<int>(FREQ_MAX)) {
            std::vector<int> f(n);
            for (int i = 0; i < n; ++i) f[i] = std::max(1, freq(i) >> 1);
            std::fill(bit.begin(), bit.end(), 0);
            total = 0;
            for (int i = 0; i < n; ++i) add(i, f[i]);
        }
    }
};

struct RangeEncoder {
    std::string out;
    uint64_t low = 0;
    uint32_t range = 0xFFFFFFFFu;
    uint64_t cache_size = 1;
    uint8_t cache = 0;
    RangeModel model{NSYM};

    void shift_low() {
        if (low < 0xFF000000ull || (low >> 32) != 0) {
            uint8_t temp = cache;
            do {
                out.push_back(static_cast<char>(temp + static_cast<uint8_t>(low >> 32)));
                temp = 0xFF;
            } while (--cache_size != 0);
            cache = static_cast<uint8_t>((low >> 24) & 0xFFu);
            cache_size = 1;
        } else {
            ++cache_size;
        }
        low = (low & 0x00FFFFFFull) << 8;
    }

    void encode(int sym) {
        int cum_low = model.prefix(sym);
        int f = model.freq(sym);
        uint32_t r = range / static_cast<uint32_t>(model.total);
        low += static_cast<uint64_t>(r) * static_cast<uint32_t>(cum_low);
        range = r * static_cast<uint32_t>(f);
        while (range < RC_TOP) {
            range <<= 8;
            shift_low();
        }
        model.bump(sym);
    }

    std::string finish() {
        encode(SYM_EOS);
        for (int i = 0; i < 5; ++i) shift_low();
        return std::move(out);
    }
};

struct RangeDecoder {
    const std::string& in;
    size_t pos = 0;
    uint32_t code = 0;
    uint32_t range = 0xFFFFFFFFu;
    RangeModel model{NSYM};
    bool error = false;

    explicit RangeDecoder(const std::string& input) : in(input) {
        for (int i = 0; i < 5; ++i) {
            code <<= 8;
            if (pos < in.size()) code |= static_cast<unsigned char>(in[pos++]);
        }
    }

    int decode() {
        if (error) return -1;
        uint32_t r = range / static_cast<uint32_t>(model.total);
        uint32_t v = code / r;
        if (v >= static_cast<uint32_t>(model.total)) { error = true; return -1; }
        int cum_low;
        int sym = model.locate(static_cast<int>(v), cum_low);
        int f = model.freq(sym);
        if (f <= 0 || static_cast<uint32_t>(cum_low) > v ||
            v >= static_cast<uint32_t>(cum_low + f)) {
            error = true;
            return -1;
        }
        code -= r * static_cast<uint32_t>(cum_low);
        range = r * static_cast<uint32_t>(f);
        while (range < RC_TOP) {
            range <<= 8;
            code <<= 8;
            if (pos < in.size()) code |= static_cast<unsigned char>(in[pos++]);
        }
        model.bump(sym);
        return sym;
    }
};

// ---------------------------------------------------------------------------
// Block compression / decompression
// ---------------------------------------------------------------------------
constexpr uint32_t MIN_BLOCK = 1024;
constexpr uint32_t MAX_BLOCK = 1048576;
constexpr uint32_t DEFAULT_BLOCK = 262144;
constexpr uint8_t FLAG_COMPRESSED = 0;
constexpr uint8_t FLAG_RAW = 1;
constexpr size_t BLOCK_HDR = 4 + 4 + 4 + 1 + 4;  // 17 bytes
constexpr size_t FILE_HDR = 4 + 4 + 8 + 4;       // 20 bytes

// Encode one raw block. Payload = coder stream (or raw bytes) + trailing CRC32.
bool encode_block(const std::vector<unsigned char>& raw, uint8_t& flag,
                  std::string& payload, uint32_t& primary) {
    size_t n = raw.size();
    if (n == 0 || n > MAX_BLOCK) return false;

    BwtResult bwt = bwt_forward(raw.data(), static_cast<int>(n));
    std::vector<unsigned char> mtf = mtf_forward(bwt.lf);
    std::vector<int> rle = rle0_encode(mtf);

    RangeEncoder enc;
    for (int sym : rle) enc.encode(sym);
    std::string stream = enc.finish();

    if (stream.size() + 4 < n) {
        flag = FLAG_COMPRESSED;
        primary = static_cast<uint32_t>(bwt.primary);
        payload = std::move(stream);
        uint32_t c = crc32_update(0,
            reinterpret_cast<const unsigned char*>(payload.data()), payload.size());
        put_u32(payload, c);
    } else {
        flag = FLAG_RAW;
        primary = 0;
        payload.assign(reinterpret_cast<const char*>(raw.data()), n);
        put_u32(payload, crc32_buf(raw));
    }
    return true;
}

// Decode one payload into exactly expect_len raw bytes; every step is bounded.
bool decode_block(const std::string& payload, uint8_t flag, uint32_t primary32,
                  uint32_t expect_len, std::vector<unsigned char>& raw_out) {
    if (payload.size() < 4) return false;
    size_t body_len = payload.size() - 4;
    uint32_t stored_crc;
    size_t cpos = body_len;
    if (!get_u32(payload, cpos, stored_crc)) return false;

    if (flag == FLAG_RAW) {
        if (body_len != expect_len || primary32 != 0) return false;
        raw_out.resize(expect_len);
        if (expect_len > 0) std::memcpy(raw_out.data(), payload.data(), expect_len);
        if (crc32_buf(raw_out) != stored_crc) return false;
        return true;
    }
    if (flag != FLAG_COMPRESSED) return false;
    if (primary32 >= expect_len) return false;

    const std::string body(payload.data(), body_len);
    uint32_t calc_crc = crc32_update(0,
        reinterpret_cast<const unsigned char*>(body.data()), body.size());
    if (calc_crc != stored_crc) return false;

    const int n = static_cast<int>(expect_len);
    std::vector<unsigned char> mtf;
    mtf.reserve(n);
    RangeDecoder dec(body);

    // Inverse RLE0 straight into the MTF stream with hard output caps.
    // Run digits d in {1,2} arrive least-significant first: k = sum d_i * 2^i.
    uint64_t pending = 0;  // accumulated zero-run length
    uint64_t weight = 1;   // 2^i
    auto flush_zeros = [&](uint64_t k) -> bool {
        if (k > static_cast<uint64_t>(n) ||
            static_cast<uint64_t>(mtf.size()) + k > static_cast<uint64_t>(n))
            return false;
        mtf.insert(mtf.end(), static_cast<size_t>(k), 0);
        return true;
    };

    int sym;
    while ((sym = dec.decode()) != SYM_EOS) {
        if (sym < 0 || sym >= NSYM) return false;
        if (sym == SYM_RUNA || sym == SYM_RUNB) {
            uint64_t digit = (sym == SYM_RUNA) ? 1ull : 2ull;
            // Guard the running bijective-base-2 value against 64-bit overflow.
            if (weight > (std::numeric_limits<uint64_t>::max() >> 2) ||
                digit > (std::numeric_limits<uint64_t>::max() - pending) / weight)
                return false;
            pending += digit * weight;
            weight <<= 1;
            if (pending > static_cast<uint64_t>(n)) return false;  // bomb guard
            continue;
        }
        if (pending != 0) {
            if (!flush_zeros(pending)) return false;
            pending = 0;
            weight = 1;
        }
        if (sym < 1 || sym > 255) return false;
        if (mtf.size() >= static_cast<size_t>(n)) return false;
        mtf.push_back(static_cast<unsigned char>(sym));
    }
    if (dec.error) return false;
    if (pending != 0 && !flush_zeros(pending)) return false;
    if (static_cast<int>(mtf.size()) != n) return false;

    std::vector<unsigned char> bwt_col;
    if (!mtf_inverse(mtf, bwt_col)) return false;
    if (!bwt_inverse(bwt_col, static_cast<int>(primary32), raw_out)) return false;
    return static_cast<int>(raw_out.size()) == n;
}

// ---------------------------------------------------------------------------
// Container
// ---------------------------------------------------------------------------
struct BlockMeta {
    uint32_t raw_len;
    uint32_t comp_len;
    uint32_t primary;
    uint8_t flags;
    uint32_t crc;
    size_t payload_off;
};

struct Archive {
    uint32_t block_size = 0;
    uint64_t raw_total = 0;
    uint32_t num_blocks = 0;
    std::vector<BlockMeta> blocks;
    std::string bytes;
};

bool parse_archive(const std::string& file, Archive& ar) {
    ar.bytes = file;
    if (file.size() < FILE_HDR) return false;
    if (!(file[0] == 'B' && file[1] == 'W' && file[2] == 'T' && file[3] == '1'))
        return false;
    size_t pos = 4;
    if (!get_u32(file, pos, ar.block_size)) return false;
    if (ar.block_size < MIN_BLOCK || ar.block_size > MAX_BLOCK) return false;
    if (!get_u64(file, pos, ar.raw_total)) return false;
    if (!get_u32(file, pos, ar.num_blocks)) return false;

    if (ar.raw_total == 0) return ar.num_blocks == 0 && pos == file.size();
    if (ar.num_blocks == 0) return false;

    ar.blocks.reserve(std::min<uint64_t>(ar.num_blocks, 1u << 20));
    uint64_t raw_sum = 0;
    for (uint32_t b = 0; b < ar.num_blocks; ++b) {
        BlockMeta m{};
        if (!get_u32(file, pos, m.raw_len)) return false;
        if (!get_u32(file, pos, m.comp_len)) return false;
        if (!get_u32(file, pos, m.primary)) return false;
        if (!get_u8(file, pos, m.flags)) return false;
        if (!get_u32(file, pos, m.crc)) return false;
        if (m.raw_len < 1 || m.raw_len > ar.block_size) return false;
        if (m.flags != FLAG_COMPRESSED && m.flags != FLAG_RAW) return false;
        uint64_t max_payload;
        if (m.flags == FLAG_COMPRESSED) {
            if (m.primary >= m.raw_len) return false;
            max_payload = static_cast<uint64_t>(m.raw_len) * 2 + 64;
        } else {
            if (m.primary != 0) return false;
            max_payload = static_cast<uint64_t>(m.raw_len) + 4;
        }
        if (m.comp_len < 4 || static_cast<uint64_t>(m.comp_len) > max_payload)
            return false;
        m.payload_off = pos;
        if (static_cast<uint64_t>(pos) + m.comp_len > file.size()) return false;
        pos += m.comp_len;
        raw_sum += m.raw_len;
        if (raw_sum > ar.raw_total) return false;
        ar.blocks.push_back(m);
    }
    if (raw_sum != ar.raw_total) return false;
    if (pos != file.size()) return false;  // trailing garbage rejected
    return true;
}

// Decode and verify every block; optionally stream to out (nullptr = verify).
bool decode_all(const Archive& ar, std::ofstream* out, uint32_t& whole_crc) {
    uint32_t crc = 0;
    bool first = true;
    uint64_t total = 0;
    std::vector<unsigned char> raw;
    for (const BlockMeta& m : ar.blocks) {
        std::string payload(ar.bytes.data() + m.payload_off, m.comp_len);
        if (!decode_block(payload, m.flags, m.primary, m.raw_len, raw)) return false;
        if (raw.size() != m.raw_len) return false;
        if (crc32_buf(raw) != m.crc) return false;
        if (first) { crc = crc32_buf(raw); first = false; }
        else crc = crc32_update(crc, raw.data(), raw.size());
        if (out) out->write(reinterpret_cast<const char*>(raw.data()),
                            static_cast<std::streamsize>(raw.size()));
        total += raw.size();
    }
    if (total != ar.raw_total) return false;
    if (ar.raw_total == 0) crc = 0;
    whole_crc = crc;
    return true;
}

// ---------------------------------------------------------------------------
// Commands
// ---------------------------------------------------------------------------
std::string hex8(uint32_t v) {
    char buf[9];
    std::snprintf(buf, sizeof(buf), "%08x", v);
    return std::string(buf);
}

bool read_file(const std::string& path, std::string& data) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    f.seekg(0, std::ios::end);
    std::streamoff len = f.tellg();
    if (len < 0) return false;
    f.seekg(0, std::ios::beg);
    data.resize(static_cast<size_t>(len));
    if (len > 0) f.read(data.data(), len);
    return static_cast<bool>(f);
}

int cmd_invalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}

int cmd_corrupt() {
    std::cout << "{\"ok\":false,\"error\":\"CORRUPT\"}\n";
    return 1;
}

int cmd_compress(int argc, char** argv) {
    if (argc < 4 || argc > 5) return cmd_invalid();
    uint32_t block_size = DEFAULT_BLOCK;
    if (argc == 5) {
        try {
            size_t used = 0;
            std::string s = argv[4];
            int v = std::stoi(s, &used);
            if (used != s.size() || v < static_cast<int>(MIN_BLOCK) ||
                v > static_cast<int>(MAX_BLOCK))
                return cmd_invalid();
            block_size = static_cast<uint32_t>(v);
        } catch (...) {
            return cmd_invalid();
        }
    }
    std::string data;
    if (!read_file(argv[2], data)) return cmd_invalid();

    const uint32_t num_blocks = data.empty()
        ? 0u
        : static_cast<uint32_t>((data.size() + block_size - 1) / block_size);
    std::string out;
    out.reserve(FILE_HDR + data.size() / 4 + num_blocks * BLOCK_HDR);
    out.append("BWT1", 4);
    put_u32(out, block_size);
    put_u64(out, static_cast<uint64_t>(data.size()));
    put_u32(out, num_blocks);

    const uint32_t whole_crc = crc32_update(0,
        reinterpret_cast<const unsigned char*>(data.data()), data.size());
    uint32_t blocks_written = 0;
    for (size_t off = 0; off < data.size(); off += block_size) {
        size_t chunk = std::min<size_t>(block_size, data.size() - off);
        std::vector<unsigned char> raw(chunk);
        std::memcpy(raw.data(), data.data() + off, chunk);
        uint8_t flag;
        uint32_t primary;
        std::string payload;
        if (!encode_block(raw, flag, payload, primary) ||
            payload.size() > static_cast<size_t>(UINT32_MAX - BLOCK_HDR))
            return cmd_invalid();
        put_u32(out, static_cast<uint32_t>(chunk));
        put_u32(out, static_cast<uint32_t>(payload.size()));
        put_u32(out, primary);
        out.push_back(static_cast<char>(flag));
        put_u32(out, crc32_buf(raw));
        out.append(payload);
        ++blocks_written;
    }
    if (blocks_written != num_blocks) return cmd_invalid();

    std::ofstream f(argv[3], std::ios::binary | std::ios::trunc);
    if (!f) return cmd_invalid();
    f.write(out.data(), static_cast<std::streamsize>(out.size()));
    if (!f) return cmd_corrupt();

    double ratio = data.empty()
        ? 0.0
        : static_cast<double>(data.size()) / static_cast<double>(out.size());
    std::printf("{\"op\":\"compress\",\"ok\":true,\"raw_bytes\":%zu,\"compressed_bytes\":%zu,"
                "\"blocks\":%u,\"ratio\":%.6f,\"crc32\":\"%s\"}\n",
                data.size(), out.size(), num_blocks, ratio, hex8(whole_crc).c_str());
    return 0;
}

int cmd_decompress(int argc, char** argv) {
    if (argc != 4) return cmd_invalid();
    std::string file;
    if (!read_file(argv[2], file)) return cmd_invalid();
    Archive ar;
    if (!parse_archive(file, ar)) return cmd_corrupt();
    std::ofstream out(argv[3], std::ios::binary | std::ios::trunc);
    if (!out) return cmd_invalid();
    uint32_t whole_crc = 0;
    if (!decode_all(ar, &out, whole_crc)) return cmd_corrupt();
    if (!out) return cmd_corrupt();
    std::printf("{\"op\":\"decompress\",\"ok\":true,\"raw_bytes\":%llu,\"blocks\":%u,"
                "\"crc32\":\"%s\"}\n",
                static_cast<unsigned long long>(ar.raw_total), ar.num_blocks,
                hex8(whole_crc).c_str());
    return 0;
}

int cmd_verify(int argc, char** argv) {
    if (argc != 3) return cmd_invalid();
    std::string file;
    if (!read_file(argv[2], file)) return cmd_invalid();
    Archive ar;
    if (!parse_archive(file, ar)) return cmd_corrupt();
    uint32_t whole_crc = 0;
    if (!decode_all(ar, nullptr, whole_crc)) return cmd_corrupt();
    std::printf("{\"op\":\"verify\",\"ok\":true,\"raw_bytes\":%llu,\"blocks\":%u,"
                "\"crc32\":\"%s\"}\n",
                static_cast<unsigned long long>(ar.raw_total), ar.num_blocks,
                hex8(whole_crc).c_str());
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark payload (deterministic)
// ---------------------------------------------------------------------------
struct Xorshift32 {
    uint32_t s = 0x12345678u;
    uint32_t next() {
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        return s;
    }
};

long peak_rss_bytes() {
#if defined(__unix__) || defined(__APPLE__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) {
#if defined(__APPLE__)
        return static_cast<long>(ru.ru_maxrss);  // bytes on macOS
#else
        return static_cast<long>(ru.ru_maxrss) * 1024L;  // KiB on Linux
#endif
    }
#endif
    return -1;
}

int cmd_bench() {
    constexpr size_t TOTAL = 3u * 1024u * 1024u;       // 3 MiB
    constexpr size_t SEG1 = 1u * 1024u * 1024u;        // repetitive / periodic
    constexpr size_t SEG2 = 3u * 1024u * 1024u / 2u;   // 1.5 MiB structured text
    // SEG3 = 0.5 MiB high-entropy pseudo-random
    std::string data;
    data.reserve(TOTAL);

    // Segment 1: extreme uniform runs and short periodic sequences.
    const char* period = "BANANA_BWT_TEST_0123456789_";
    const size_t plen = std::strlen(period);
    size_t p1 = 0;
    while (p1 < SEG1) {
        size_t unit = (p1 % 3 == 0) ? 65536u : plen * 256u;
        size_t take = std::min(unit, SEG1 - p1);
        if (p1 % 3 == 0) {
            data.append(take, static_cast<char>('A' + (p1 / unit) % 26));
        } else {
            for (size_t i = 0; i < take; ++i) data.push_back(period[i % plen]);
        }
        p1 += take;
    }

    // Segment 2: structured JSON-ish log lines.
    const char* hosts[] = {"node-a1", "node-b2", "node-c3", "node-d4"};
    const char* levels[] = {"INFO", "WARN", "ERROR", "DEBUG"};
    const char* msgs[] = {
        "request handled path=/api/v1/objects status=200 latency_ms=12",
        "cache eviction completed region=hot entries=4096",
        "replication heartbeat ok lag_bytes=0 segment=journal",
        "checkpoint flushed durable=true offset=88012341",
        "gc sweep finished reclaimed_bytes=1048576 pause_us=310"};
    char line[512];
    while (data.size() < SEG1 + SEG2) {
        unsigned seq = static_cast<unsigned>(data.size());
        int h = seq % 4, l = (seq / 7) % 4, m = (seq / 13) % 5;
        int lenw = std::snprintf(line, sizeof(line),
            "{\"ts\":%010u,\"host\":\"%s\",\"level\":\"%s\",\"pid\":%d,"
            "\"msg\":\"%s\",\"seq\":%u}\n",
            1700000000u + (seq % 100000u), hosts[h], levels[l],
            1000 + int(seq % 31), msgs[m], seq);
        if (lenw <= 0) return cmd_invalid();
        size_t room = SEG1 + SEG2 - data.size();
        data.append(line, std::min<size_t>(static_cast<size_t>(lenw), room));
    }

    // Segment 3: pseudo-random high-entropy bytes.
    Xorshift32 rng;
    while (data.size() < TOTAL) {
        uint32_t v = rng.next();
        for (int i = 0; i < 4 && data.size() < TOTAL; ++i)
            data.push_back(static_cast<char>((v >> (8 * i)) & 0xFFu));
    }
    if (data.size() != TOTAL) {
        std::cout << "{\"ok\":false}\n";
        return 1;
    }

    auto t0 = std::chrono::steady_clock::now();

    const uint32_t block_size = DEFAULT_BLOCK;
    const uint32_t num_blocks =
        static_cast<uint32_t>((data.size() + block_size - 1) / block_size);
    std::string arc;
    arc.reserve(FILE_HDR + data.size() / 3);
    arc.append("BWT1", 4);
    put_u32(arc, block_size);
    put_u64(arc, static_cast<uint64_t>(data.size()));
    put_u32(arc, num_blocks);
    for (size_t off = 0; off < data.size(); off += block_size) {
        size_t chunk = std::min<size_t>(block_size, data.size() - off);
        std::vector<unsigned char> raw(chunk);
        std::memcpy(raw.data(), data.data() + off, chunk);
        uint8_t flag;
        uint32_t primary;
        std::string payload;
        if (!encode_block(raw, flag, payload, primary)) {
            std::cout << "{\"ok\":false}\n";
            return 1;
        }
        put_u32(arc, static_cast<uint32_t>(chunk));
        put_u32(arc, static_cast<uint32_t>(payload.size()));
        put_u32(arc, primary);
        arc.push_back(static_cast<char>(flag));
        put_u32(arc, crc32_buf(raw));
        arc.append(payload);
    }

    // Full parse + decode + byte-wise verification.
    Archive parsed;
    bool ok = parse_archive(arc, parsed);
    std::string restored;
    restored.reserve(data.size());
    uint32_t whole_crc = 0;
    if (ok) {
        uint32_t crc = 0;
        bool first = true;
        std::vector<unsigned char> raw;
        for (const BlockMeta& m : parsed.blocks) {
            std::string payload(arc.data() + m.payload_off, m.comp_len);
            if (!decode_block(payload, m.flags, m.primary, m.raw_len, raw) ||
                crc32_buf(raw) != m.crc) {
                ok = false;
                break;
            }
            if (first) { crc = crc32_buf(raw); first = false; }
            else crc = crc32_update(crc, raw.data(), raw.size());
            restored.append(reinterpret_cast<const char*>(raw.data()), raw.size());
        }
        if (ok) {
            whole_crc = crc;
            ok = restored.size() == data.size() &&
                 std::memcmp(restored.data(), data.data(), data.size()) == 0;
        }
    }

    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    double ratio = static_cast<double>(data.size()) / static_cast<double>(arc.size());
    long rss = peak_rss_bytes();

    if (!ok) {
        std::printf("{\"ok\":false,\"raw_bytes\":%zu,\"ratio\":%.6f,\"seconds\":%.6f}\n",
                    data.size(), ratio, seconds);
        return 1;
    }
    std::printf("{\"ok\":true,\"raw_bytes\":%zu,\"compressed_bytes\":%zu,\"ratio\":%.6f,"
                "\"blocks\":%u,\"exact_match\":true,\"crc32\":\"%s\",\"seconds\":%.6f,"
                "\"peak_rss_bytes\":%ld}\n",
                data.size(), arc.size(), ratio, num_blocks, hex8(whole_crc).c_str(),
                seconds, rss);
    return 0;
}

// Hidden self-test: exercise each transform stage and the full block path.
int cmd_selftest() {
    std::string data;
    const char* words[] = {"the ", "quick ", "brown ", "fox ", "banana "};
    for (int r = 0; r < 300; ++r)
        for (const char* w : words) data.append(w);
    for (int i = 0; i < 500; ++i) data.push_back(static_cast<char>((i * 131 + 17) & 0xFF));

    const size_t bs = 1024;
    int failures = 0;
    for (size_t off = 0; off < data.size(); off += bs) {
        size_t chunk = std::min(bs, data.size() - off);
        std::vector<unsigned char> raw(chunk);
        std::memcpy(raw.data(), data.data() + off, chunk);

        BwtResult bwt = bwt_forward(raw.data(), static_cast<int>(chunk));
        std::vector<unsigned char> bwt_back;
        if (!bwt_inverse(bwt.lf, bwt.primary, bwt_back) || bwt_back != raw) {
            std::fprintf(stderr, "selftest: BWT stage mismatch at off=%zu\n", off);
            ++failures;
            continue;
        }
        std::vector<unsigned char> mtf = mtf_forward(bwt.lf);
        std::vector<unsigned char> mtf_back;
        if (!mtf_inverse(mtf, mtf_back) || mtf_back != bwt.lf) {
            std::fprintf(stderr, "selftest: MTF stage mismatch at off=%zu\n", off);
            ++failures;
            continue;
        }
        uint8_t flag;
        uint32_t primary;
        std::string payload;
        if (!encode_block(raw, flag, payload, primary)) {
            std::fprintf(stderr, "selftest: encode failed off=%zu\n", off);
            ++failures;
            continue;
        }
        std::vector<unsigned char> dec;
        if (!decode_block(payload, flag, primary, static_cast<uint32_t>(chunk), dec) ||
            dec != raw) {
            std::fprintf(stderr, "selftest: block roundtrip mismatch off=%zu flag=%u\n",
                         off, flag);
            ++failures;
        }
    }
    if (failures == 0) std::printf("SELFTEST OK bytes=%zu\n", data.size());
    else std::printf("SELFTEST %d FAILURES\n", failures);
    return failures ? 1 : 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return cmd_invalid();
    std::string op = argv[1];
    if (op == "compress") return cmd_compress(argc, argv);
    if (op == "decompress") return cmd_decompress(argc, argv);
    if (op == "verify") return cmd_verify(argc, argv);
    if (op == "bench") return cmd_bench();
    if (op == "selftest") return cmd_selftest();
    return cmd_invalid();
}
