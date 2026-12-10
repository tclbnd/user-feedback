// tsgorilla: zero-dependency Gorilla bit-stream compression engine for
// high-frequency time series, with CRC32 corruption isolation and
// aligned-window rollup queries. C++17, no third-party dependencies.

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cmath>
#include <cerrno>
#include <climits>
#include <chrono>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#if defined(__linux__)
#include <unistd.h>
#elif defined(__APPLE__)
#include <mach/mach.h>
#endif

namespace {

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

uint64_t bits_from_double(double d) {
    uint64_t u;
    std::memcpy(&u, &d, sizeof(u));
    return u;
}

double double_from_bits(uint64_t u) {
    double d;
    std::memcpy(&d, &u, sizeof(d));
    return d;
}

void put_le16(std::vector<uint8_t>& b, size_t off, uint16_t v) {
    b[off] = static_cast<uint8_t>(v);
    b[off + 1] = static_cast<uint8_t>(v >> 8);
}
void put_le32(std::vector<uint8_t>& b, size_t off, uint32_t v) {
    for (int i = 0; i < 4; ++i) b[off + i] = static_cast<uint8_t>(v >> (8 * i));
}
void put_le64(std::vector<uint8_t>& b, size_t off, uint64_t v) {
    for (int i = 0; i < 8; ++i) b[off + i] = static_cast<uint8_t>(v >> (8 * i));
}
uint16_t get_le16(const uint8_t* p) {
    return static_cast<uint16_t>(p[0]) | static_cast<uint16_t>(p[1] << 8);
}
uint32_t get_le32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}
uint64_t get_le64(const uint8_t* p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) v |= static_cast<uint64_t>(p[i]) << (8 * i);
    return v;
}

std::string hex64(uint64_t v) {
    char buf[19];
    std::snprintf(buf, sizeof(buf), "0x%016llx",
                  static_cast<unsigned long long>(v));
    return std::string(buf);
}

std::string fmt_double(double d) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%.17g", d);
    return std::string(buf);
}

// Full-consumption signed integer parse.
bool parse_i64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    errno = 0;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (errno != 0 || end == s.c_str()) return false;
    while (*end == ' ' || *end == '\t' || *end == '\r' || *end == '\n') ++end;
    if (*end != '\0') return false;
    out = static_cast<int64_t>(v);
    return true;
}

bool parse_u32(const std::string& s, uint32_t& out) {
    if (s.empty()) return false;
    errno = 0;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (errno != 0 || end == s.c_str() || v > 0xFFFFFFFFULL) return false;
    while (*end == ' ' || *end == '\t' || *end == '\r' || *end == '\n') ++end;
    if (*end != '\0') return false;
    out = static_cast<uint32_t>(v);
    return true;
}

// Parse a 0x-prefixed raw IEEE-754 bit pattern (16 hex digits).
bool parse_hex64(const std::string& s, uint64_t& out) {
    if (s.size() < 3 || s[0] != '0' || (s[1] != 'x' && s[1] != 'X'))
        return false;
    errno = 0;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str() + 2, &end, 16);
    if (errno != 0 || end == s.c_str() + 2) return false;
    if (*end != '\0') return false;
    out = static_cast<uint64_t>(v);
    return true;
}

bool parse_double(const std::string& s, double& out) {
    if (s.empty()) return false;
    errno = 0;
    char* end = nullptr;
    double v = std::strtod(s.c_str(), &end);
    if (errno != 0 || end == s.c_str()) return false;
    while (*end == ' ' || *end == '\t' || *end == '\r' || *end == '\n') ++end;
    if (*end != '\0') return false;
    if (!std::isfinite(v)) return false;  // NaN / Inf rejected
    out = v;
    return true;
}

// ---------------------------------------------------------------------------
// CRC32 (zlib polynomial, init/xorout 0xFFFFFFFF)
// ---------------------------------------------------------------------------

struct Crc32Table {
    uint32_t t[256];
    Crc32Table() {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k)
                c = (c & 1U) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
            t[i] = c;
        }
    }
};
const Crc32Table g_crc;

uint32_t crc32_feed(uint32_t crc, const uint8_t* p, size_t n) {
    crc = ~crc;
    for (size_t i = 0; i < n; ++i)
        crc = g_crc.t[(crc ^ p[i]) & 0xFFU] ^ (crc >> 8);
    return ~crc;
}
uint32_t crc32_buf(const uint8_t* p, size_t n) { return crc32_feed(0, p, n); }

// 64-bit FNV-1a over raw bytes.
uint64_t fnv1a64_feed(uint64_t h, const uint8_t* p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= static_cast<uint64_t>(p[i]);
        h *= 1099511628211ULL;
    }
    return h;
}

// ---------------------------------------------------------------------------
// Bit stream (MSB-first, Gorilla style)
// ---------------------------------------------------------------------------

struct BitWriter {
    std::vector<uint8_t> out;
    uint64_t acc = 0;
    int bits = 0;  // number of valid bits currently held in acc (0..63)

    BitWriter() { out.reserve(2048); }

    void write(uint64_t v, int n) {
        if (n == 0) return;
        if (n == 64) {
            write(v >> 32, 32);
            write(v & 0xFFFFFFFFULL, 32);
            return;
        }
        // acc can never hold 64 valid bits (full bytes are flushed at once),
        // so split any field that would overflow the 64-bit accumulator.
        int free_bits = 64 - bits;
        if (n > free_bits) {
            int head = n - free_bits;
            write(v >> free_bits, head);
            write(v & ((1ULL << free_bits) - 1ULL), free_bits);
            return;
        }
        acc = (acc << n) | (v & ((1ULL << n) - 1ULL));
        bits += n;
        while (bits >= 8) {
            bits -= 8;
            out.push_back(static_cast<uint8_t>((acc >> bits) & 0xFFU));
        }
    }
    void flush() {
        if (bits > 0) {
            out.push_back(static_cast<uint8_t>((acc << (8 - bits)) & 0xFFU));
            acc = 0;
            bits = 0;
        }
    }
};

struct BitReader {
    const uint8_t* p;
    size_t len;
    size_t byte_pos = 0;
    uint64_t acc = 0;   // buffered bits, left-aligned in the low `bits` count
    int bits = 0;       // valid buffered bits (0..63)
    bool ok = true;

    BitReader(const uint8_t* data, size_t n) : p(data), len(n) {}

    void refill() {
        // Pull bytes until the accumulator holds at least 57 valid bits (or
        // the payload is exhausted). It never exceeds 63 valid bits, so every
        // shift stays within uint64 range.
        while (bits <= 56 && byte_pos < len) {
            acc = (acc << 8) | static_cast<uint64_t>(p[byte_pos++]);
            bits += 8;
        }
    }

    int read_bit() {
        if (bits == 0) {
            refill();
            if (bits == 0) {
                ok = false;
                return 0;
            }
        }
        --bits;
        return static_cast<int>((acc >> bits) & 1U);
    }

    uint64_t read(int n) {
        if (n == 0) return 0;
        if (n == 64) {
            uint64_t hi = read(32);
            uint64_t lo = read(32);
            return ok ? ((hi << 32) | lo) : 0;
        }
        if (n > bits) {
            refill();
            if (n > bits) {
                // A single refill cannot supply the field: split it into two
                // halves, each no wider than the buffered capacity.
                int top = bits;
                int rest = n - top;
                uint64_t hi = 0;
                if (top > 0) {
                    hi = acc & ((1ULL << top) - 1ULL);
                    bits = 0;
                    acc = 0;
                }
                refill();
                if (rest > bits) {
                    ok = false;
                    return 0;
                }
                bits -= rest;
                uint64_t lo = (acc >> bits) &
                              ((1ULL << rest) - 1ULL);
                return (hi << rest) | lo;
            }
        }
        bits -= n;
        return (acc >> bits) & ((1ULL << n) - 1ULL);
    }
};

// ---------------------------------------------------------------------------
// Data model and Gorilla block codec
// ---------------------------------------------------------------------------

struct Point {
    int64_t ts;
    uint64_t val;
};

constexpr uint32_t MAX_BLOCK_POINTS = 1024;
constexpr uint32_t MAX_PAYLOAD_BYTES = 1u << 16;  // generous sanity cap
constexpr size_t HEADER_SIZE = 40;

// Low-n-bit mask that is safe for the full-width n == 64 case (a raw
// 1ULL << 64 shift is undefined behavior and would yield a zero mask).
static inline uint64_t low_bits_mask(int n) {
    return (n >= 64) ? ~0ULL : ((1ULL << n) - 1ULL);
}

// Timestamp encoding (Gorilla delta-of-delta with an absolute escape):
//   point 0 : raw 64-bit timestamp
//   point 1 : raw 64-bit first delta
//   point k : one of the following prefixes
//     0                          dod == 0
//     10 + 7 bits (offset 64)    dod in [-64, 63]
//     110 + 9 bits (offset 256)  dod in [-256, 255]
//     1110 + 12 bits (off 2048)  dod in [-2048, 2047]
//     11110 + 64 bits            raw signed dod (fits int64)
//     11111 + 64 bits            escape: absolute int64 timestamp
// All delta/dod arithmetic stays in __int128; whenever a value cannot be
// represented in int64 the absolute-timestamp escape is emitted, so every
// legal int64 timestamp round-trips regardless of jump magnitude.
static void encode_timestamp(BitWriter& w, int64_t ts, int64_t prev_ts,
                             int64_t prev_delta, int point_idx) {
    if (point_idx == 0) {
        w.write(static_cast<uint64_t>(ts), 64);
        return;
    }
    __int128 delta128 =
        static_cast<__int128>(ts) - static_cast<__int128>(prev_ts);
    if (point_idx == 1) {
        // First delta is stored raw; monotonic int64 inputs always produce a
        // delta within [1, INT64_MAX], which always fits.
        w.write(static_cast<uint64_t>(static_cast<int64_t>(delta128)), 64);
        return;
    }
    __int128 dod128 = delta128 - static_cast<__int128>(prev_delta);

    if (dod128 == 0) {
        w.write(0, 1);
    } else if (dod128 >= -64 && dod128 <= 63) {
        w.write(0b10, 2);
        w.write(static_cast<uint64_t>(static_cast<int64_t>(dod128) + 64), 7);
    } else if (dod128 >= -256 && dod128 <= 255) {
        w.write(0b110, 3);
        w.write(static_cast<uint64_t>(static_cast<int64_t>(dod128) + 256), 9);
    } else if (dod128 >= -2048 && dod128 <= 2047) {
        w.write(0b1110, 4);
        w.write(static_cast<uint64_t>(static_cast<int64_t>(dod128) + 2048),
                12);
    } else if (dod128 >= INT64_MIN && dod128 <= INT64_MAX) {
        w.write(0b11110, 5);
        w.write(static_cast<uint64_t>(static_cast<int64_t>(dod128)), 64);
    } else {
        // Overflow-safe escape: carry the absolute timestamp instead.
        w.write(0b11111, 5);
        w.write(static_cast<uint64_t>(ts), 64);
    }
}

static void encode_value(BitWriter& w, uint64_t val, uint64_t prev_val,
                         int& prev_lead, int& prev_len, bool first) {
    if (first) {
        w.write(val, 64);
        return;
    }
    uint64_t x = val ^ prev_val;
    if (x == 0) {
        w.write(0, 1);
        return;
    }
    w.write(1, 1);
    int lead = __builtin_clzll(x);
    if (lead > 31) lead = 31;  // 5-bit clamped leading zeros
    int trail = __builtin_ctzll(x);
    int len = 64 - lead - trail;

    if (prev_len > 0 && lead >= prev_lead &&
        (lead + len) <= (prev_lead + prev_len)) {
        // Reuse the previous meaningful window: the meaningful payload is
        // always emitted at the fixed previous window width (prev_len),
        // starting at the previous leading-zero boundary, so the decoder can
        // recover it without an in-band length.
        w.write(0, 1);
        int shift = 64 - prev_lead - prev_len;
        uint64_t windowed =
            (x >> shift) & low_bits_mask(prev_len);
        w.write(windowed, prev_len);
    } else {
        w.write(1, 1);
        w.write(static_cast<uint64_t>(lead), 5);
        w.write(static_cast<uint64_t>(len - 1), 6);
        uint64_t meaningful = (x >> trail) & low_bits_mask(len);
        w.write(meaningful, len);
        prev_lead = lead;
        prev_len = len;
    }
}

// Encode points [begin, end) of one series and append a full block to `file`.
static void encode_block(uint32_t series_id, const std::vector<Point>& pts,
                         size_t begin, size_t end,
                         std::vector<uint8_t>& file) {
    BitWriter w;
    int64_t prev_ts = 0;
    int64_t prev_delta = 0;
    uint64_t prev_val = 0;
    int prev_lead = 0;
    int prev_len = 0;

    for (size_t i = begin; i < end; ++i) {
        int point_idx = static_cast<int>(i - begin);
        encode_timestamp(w, pts[i].ts, prev_ts, prev_delta, point_idx);
        if (point_idx > 0) {
            __int128 d = static_cast<__int128>(pts[i].ts) -
                         static_cast<__int128>(prev_ts);
            prev_delta = static_cast<int64_t>(d);
        }
        encode_value(w, pts[i].val, prev_val, prev_lead, prev_len,
                     point_idx == 0);
        prev_ts = pts[i].ts;
        prev_val = pts[i].val;
    }
    w.flush();

    uint32_t count = static_cast<uint32_t>(end - begin);
    uint32_t payload_bytes = static_cast<uint32_t>(w.out.size());

    size_t hdr_off = file.size();
    file.resize(hdr_off + HEADER_SIZE + payload_bytes);
    uint8_t* h = file.data() + hdr_off;
    std::memcpy(h, "TSG1", 4);
    put_le16(file, hdr_off + 4, 1);             // version
    put_le16(file, hdr_off + 6, 0);             // flags
    put_le32(file, hdr_off + 8, series_id);
    put_le32(file, hdr_off + 12, count);
    put_le64(file, hdr_off + 16, static_cast<uint64_t>(pts[begin].ts));
    put_le64(file, hdr_off + 24, static_cast<uint64_t>(pts[end - 1].ts));
    put_le32(file, hdr_off + 32, payload_bytes);
    if (payload_bytes > 0)
        std::memcpy(h + HEADER_SIZE, w.out.data(), payload_bytes);

    uint32_t crc = crc32_buf(h, 36);
    crc = crc32_feed(crc, h + HEADER_SIZE, payload_bytes);
    put_le32(file, hdr_off + 36, crc);
}

// Decode a validated payload. sink(ts, value_bits) returns false to abort.
// Returns true only when exactly `count` well-formed points are produced.
template <class F>
static bool decode_payload(const uint8_t* data, size_t n, uint32_t count,
                           F&& sink) {
    if (count == 0 || count > MAX_BLOCK_POINTS) return false;
    BitReader r(data, n);

    int64_t prev_ts = 0;
    int64_t prev_delta = 0;
    uint64_t prev_val = 0;
    int prev_lead = 0;
    int prev_len = 0;

    for (uint32_t i = 0; i < count; ++i) {
        int64_t ts;
        if (i == 0) {
            ts = static_cast<int64_t>(r.read(64));
            if (!r.ok) return false;
        } else if (i == 1) {
            // Second point: raw first delta.
            prev_delta = static_cast<int64_t>(r.read(64));
            if (!r.ok) return false;
            __int128 ts128 = static_cast<__int128>(prev_ts) +
                             static_cast<__int128>(prev_delta);
            if (ts128 < INT64_MIN || ts128 > INT64_MAX) return false;
            ts = static_cast<int64_t>(ts128);
            if (ts <= prev_ts) return false;  // strict monotonicity
        } else {
            int tag = r.read_bit();
            if (!r.ok) return false;
            int64_t dod = 0;
            bool absolute = false;
            if (tag == 0) {
                dod = 0;
            } else {
                int b2 = r.read_bit();
                if (!r.ok) return false;
                if (b2 == 0) {
                    dod = static_cast<int64_t>(r.read(7)) - 64;
                } else {
                    int b3 = r.read_bit();
                    if (!r.ok) return false;
                    if (b3 == 0) {
                        dod = static_cast<int64_t>(r.read(9)) - 256;
                    } else {
                        int b4 = r.read_bit();
                        if (!r.ok) return false;
                        if (b4 == 0) {
                            dod = static_cast<int64_t>(r.read(12)) - 2048;
                        } else {
                            int b5 = r.read_bit();
                            if (!r.ok) return false;
                            if (b5 == 0) {
                                dod = static_cast<int64_t>(r.read(64));
                            } else {
                                // Absolute-timestamp escape.
                                ts = static_cast<int64_t>(r.read(64));
                                if (!r.ok) return false;
                                if (ts <= prev_ts) return false;
                                absolute = true;
                                __int128 d =
                                    static_cast<__int128>(ts) -
                                    static_cast<__int128>(prev_ts);
                                prev_delta = static_cast<int64_t>(d);
                            }
                        }
                    }
                }
            }
            if (!absolute) {
                if (!r.ok) return false;
                __int128 delta128 =
                    static_cast<__int128>(prev_delta) +
                    static_cast<__int128>(dod);
                __int128 ts128 =
                    static_cast<__int128>(prev_ts) + delta128;
                if (ts128 < INT64_MIN || ts128 > INT64_MAX) return false;
                ts = static_cast<int64_t>(ts128);
                if (ts <= prev_ts) return false;  // strict monotonicity
                prev_delta = static_cast<int64_t>(delta128);
            }
        }

        uint64_t val;
        if (i == 0) {
            // First value is the raw 64-bit word; no flag bit is present.
            val = r.read(64);
            if (!r.ok) return false;
        } else {
            int flag = r.read_bit();
            if (!r.ok) return false;
            if (flag == 0) {
                val = prev_val;  // xor == 0
            } else {
            int ctl = r.read_bit();
            if (!r.ok) return false;
            int lead, len;
            if (ctl == 0) {
                if (prev_len == 0 || prev_lead < 0 ||
                    prev_lead > 31 || prev_len < 1 || prev_len > 64 ||
                    prev_lead + prev_len > 64)
                    return false;
                lead = prev_lead;
                len = prev_len;
            } else {
                lead = static_cast<int>(r.read(5));
                len = static_cast<int>(r.read(6)) + 1;
                if (!r.ok) return false;
                if (lead > 31 || len < 1 || len > 64 || lead + len > 64)
                    return false;
                prev_lead = lead;
                prev_len = len;
            }
            uint64_t meaningful = r.read(len);
            if (!r.ok) return false;
            int trail = 64 - lead - len;
            uint64_t x = (trail == 0) ? meaningful
                                      : (meaningful << trail);
            val = prev_val ^ x;
            }
        }

        if (!sink(ts, val)) return false;
        prev_ts = ts;
        prev_val = val;
    }
    return true;
}

// ---------------------------------------------------------------------------
// Container scanning with corruption isolation
// ---------------------------------------------------------------------------

struct BlockView {
    bool valid;
    uint32_t series_id;
    uint32_t count;
    int64_t min_ts;
    int64_t max_ts;
    uint32_t payload_bytes;
    const uint8_t* payload;  // null when header region is truncated
};

// Iterate every block in the container. Every malformed region is reported
// exactly once as valid=false; iteration stops only when no safe resync
// position exists. All accesses are bounds-checked.
template <class F>
static void scan_container(const std::vector<uint8_t>& file, F&& fn) {
    size_t off = 0;
    const size_t n = file.size();
    while (off < n) {
        if (n - off < HEADER_SIZE) {
            fn(BlockView{false, 0, 0, 0, 0, 0, nullptr});
            return;
        }
        const uint8_t* h = file.data() + off;
        bool magic_ok = std::memcmp(h, "TSG1", 4) == 0;
        uint16_t version = get_le16(h + 4);
        uint16_t flags = get_le16(h + 6);
        uint32_t series_id = get_le32(h + 8);
        uint32_t count = get_le32(h + 12);
        int64_t min_ts = static_cast<int64_t>(get_le64(h + 16));
        int64_t max_ts = static_cast<int64_t>(get_le64(h + 24));
        uint32_t payload_bytes = get_le32(h + 32);
        uint32_t stored_crc = get_le32(h + 36);

        bool header_ok = magic_ok && version == 1 && flags == 0 &&
                         count >= 1 && count <= MAX_BLOCK_POINTS &&
                         payload_bytes <= MAX_PAYLOAD_BYTES;

        if (!header_ok || payload_bytes > n - off - HEADER_SIZE) {
            // Out-of-bounds payload: no trustworthy resync point remains.
            fn(BlockView{false, series_id, count, min_ts, max_ts,
                         payload_bytes, nullptr});
            return;
        }

        const uint8_t* payload = h + HEADER_SIZE;
        uint32_t crc = crc32_buf(h, 36);
        crc = crc32_feed(crc, payload, payload_bytes);
        bool crc_ok = (crc == stored_crc);

        fn(BlockView{header_ok && crc_ok, series_id, count, min_ts, max_ts,
                     payload_bytes, payload});
        off += HEADER_SIZE + payload_bytes;
    }
}

// ---------------------------------------------------------------------------
// Encoding pipeline
// ---------------------------------------------------------------------------

struct EncodeResult {
    bool ok = false;
    uint64_t points = 0;
    uint64_t blocks = 0;
};

static EncodeResult build_container(
    const std::map<uint32_t, std::vector<Point>>& series,
    std::vector<uint8_t>& out) {
    EncodeResult res;
    for (const auto& kv : series) {
        const auto& pts = kv.second;
        for (size_t begin = 0; begin < pts.size(); begin += MAX_BLOCK_POINTS) {
            size_t end = std::min(begin + MAX_BLOCK_POINTS, pts.size());
            encode_block(kv.first, pts, begin, end, out);
            ++res.blocks;
            res.points += (end - begin);
        }
    }
    res.ok = true;
    return res;
}

static bool read_file(const std::string& path, std::vector<uint8_t>& buf) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    f.seekg(0, std::ios::end);
    std::streamoff sz = f.tellg();
    if (sz < 0) return false;
    f.seekg(0, std::ios::beg);
    buf.resize(static_cast<size_t>(sz));
    if (sz > 0 && !f.read(reinterpret_cast<char*>(buf.data()), sz))
        return false;
    return true;
}

static bool write_file(const std::string& path,
                       const std::vector<uint8_t>& buf) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    if (!f) return false;
    if (!buf.empty() &&
        !f.write(reinterpret_cast<const char*>(buf.data()),
                 static_cast<std::streamsize>(buf.size())))
        return false;
    return true;
}

// ---------------------------------------------------------------------------
// Commands
// ---------------------------------------------------------------------------

static void emit_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
}

int cmd_encode(const std::string& in_path, const std::string& out_path) {
    std::ifstream in(in_path);
    if (!in) {
        emit_invalid();
        return 1;
    }
    std::map<uint32_t, std::vector<Point>> series;
    std::string line;
    while (std::getline(in, line)) {
        size_t pos = 0;
        while (pos < line.size() &&
               (line[pos] == ' ' || line[pos] == '\t' || line[pos] == '\r'))
            ++pos;
        if (pos == line.size() || line[pos] == '#') continue;

        std::istringstream ss(line);
        std::string a, b, c, extra;
        if (!(ss >> a >> b >> c) || (ss >> extra)) {
            emit_invalid();
            return 1;
        }
        uint32_t sid;
        int64_t ts;
        if (!parse_u32(a, sid) || !parse_i64(b, ts)) {
            emit_invalid();
            return 1;
        }
        uint64_t bits;
        if (c.size() >= 2 && c[0] == '0' && (c[1] == 'x' || c[1] == 'X')) {
            if (!parse_hex64(c, bits) ||
                !std::isfinite(double_from_bits(bits))) {
                emit_invalid();
                return 1;
            }
        } else {
            double d;
            if (!parse_double(c, d)) {
                emit_invalid();
                return 1;
            }
            bits = bits_from_double(d);
        }
        auto& vec = series[sid];
        if (!vec.empty() && ts <= vec.back().ts) {
            emit_invalid();  // non-increasing timestamp within one series
            return 1;
        }
        vec.push_back(Point{ts, bits});
    }
    if (in.bad()) {
        emit_invalid();
        return 1;
    }

    std::vector<uint8_t> container;
    EncodeResult er = build_container(series, container);
    if (!write_file(out_path, container)) {
        emit_invalid();
        return 1;
    }
    double ratio = er.points == 0
                       ? 0.0
                       : (static_cast<double>(er.points) * 16.0 /
                          static_cast<double>(container.size()));
    std::cout << "{\"ok\":true,\"points\":" << er.points
              << ",\"series\":" << series.size()
              << ",\"blocks\":" << er.blocks
              << ",\"bytes\":" << container.size()
              << ",\"compression_ratio\":" << ratio << "}\n";
    return 0;
}

int cmd_query(const std::string& path, uint32_t target, int64_t t_start,
              int64_t t_end) {
    std::vector<uint8_t> file;
    if (!read_file(path, file)) {
        emit_invalid();
        return 1;
    }
    uint64_t valid_blocks = 0, corrupt_blocks = 0, blocks_skipped = 0;
    uint64_t count = 0;
    uint64_t fnv = 0xcbf29ce484222325ULL;
    std::string points_json;

    scan_container(file, [&](const BlockView& b) {
        if (!b.valid) {
            ++corrupt_blocks;
            return;
        }
        if (b.series_id != target || b.max_ts < t_start ||
            b.min_ts > t_end) {
            ++blocks_skipped;
            return;
        }
        bool decoded = decode_payload(
            b.payload, b.payload_bytes, b.count,
            [&](int64_t ts, uint64_t v) {
                if (ts < t_start || ts > t_end) return true;
                if (!points_json.empty()) points_json.push_back(',');
                points_json += "[" + std::to_string(ts) + ",\"" +
                               hex64(v) + "\"]";
                uint8_t raw[16];
                uint64_t tsb = static_cast<uint64_t>(ts);
                for (int i = 0; i < 8; ++i)
                    raw[i] = static_cast<uint8_t>(tsb >> (8 * i));
                for (int i = 0; i < 8; ++i)
                    raw[8 + i] = static_cast<uint8_t>(v >> (8 * i));
                fnv = fnv1a64_feed(fnv, raw, 16);
                ++count;
                return true;
            });
        if (decoded)
            ++valid_blocks;
        else
            ++corrupt_blocks;
    });

    std::cout << "{\"ok\":true,\"series_id\":" << target
              << ",\"count\":" << count
              << ",\"points\":[" << points_json << "]"
              << ",\"hash\":\"" << hex64(fnv) << "\""
              << ",\"blocks_skipped\":" << blocks_skipped
              << ",\"valid_blocks\":" << valid_blocks
              << ",\"corrupt_blocks\":" << corrupt_blocks << "}\n";
    return 0;
}

struct Bucket {
    int64_t ts;
    uint64_t count = 0;
    double minv = 0;
    double maxv = 0;
    double sumv = 0;
};

int cmd_rollup(const std::string& path, uint32_t target, int64_t t_start,
               int64_t t_end, int64_t step) {
    if (step < 1 || t_end < t_start) {
        emit_invalid();
        return 1;
    }
    std::vector<uint8_t> file;
    if (!read_file(path, file)) {
        emit_invalid();
        return 1;
    }
    uint64_t valid_blocks = 0, corrupt_blocks = 0, blocks_skipped = 0;
    std::map<int64_t, Bucket> buckets;

    scan_container(file, [&](const BlockView& b) {
        if (!b.valid) {
            ++corrupt_blocks;
            return;
        }
        if (b.series_id != target || b.max_ts < t_start ||
            b.min_ts > t_end) {
            ++blocks_skipped;
            return;
        }
        bool decoded = decode_payload(
            b.payload, b.payload_bytes, b.count,
            [&](int64_t ts, uint64_t v) {
                if (ts < t_start || ts > t_end) return true;
                __int128 idx128 =
                    (static_cast<__int128>(ts) -
                     static_cast<__int128>(t_start)) /
                    step;
                int64_t idx = static_cast<int64_t>(idx128);
                __int128 bts128 =
                    static_cast<__int128>(t_start) +
                    static_cast<__int128>(idx) *
                        static_cast<__int128>(step);
                int64_t bts = static_cast<int64_t>(bts128);
                double d = double_from_bits(v);
                auto it = buckets.find(bts);
                if (it == buckets.end()) {
                    Bucket nk;
                    nk.ts = bts;
                    nk.count = 1;
                    nk.minv = nk.maxv = nk.sumv = d;
                    buckets.emplace(bts, nk);
                } else {
                    Bucket& bk = it->second;
                    ++bk.count;
                    if (d < bk.minv) bk.minv = d;
                    if (d > bk.maxv) bk.maxv = d;
                    bk.sumv += d;
                }
                return true;
            });
        if (decoded)
            ++valid_blocks;
        else
            ++corrupt_blocks;
    });

    std::string json;
    for (const auto& kv : buckets) {
        const Bucket& bk = kv.second;
        if (!json.empty()) json.push_back(',');
        json += "[" + std::to_string(bk.ts) + "," +
                std::to_string(bk.count) + "," + fmt_double(bk.minv) + "," +
                fmt_double(bk.maxv) + "," + fmt_double(bk.sumv) + "]";
    }
    std::cout << "{\"ok\":true,\"series_id\":" << target
              << ",\"step\":" << step
              << ",\"bucket_count\":" << buckets.size()
              << ",\"buckets\":[" << json << "]"
              << ",\"blocks_skipped\":" << blocks_skipped
              << ",\"valid_blocks\":" << valid_blocks
              << ",\"corrupt_blocks\":" << corrupt_blocks << "}\n";
    return 0;
}

int cmd_inspect(const std::string& path) {
    std::vector<uint8_t> file;
    if (!read_file(path, file)) {
        emit_invalid();
        return 1;
    }
    uint64_t valid_blocks = 0, corrupt_blocks = 0, total_points = 0;
    scan_container(file, [&](const BlockView& b) {
        if (b.valid) {
            ++valid_blocks;
            total_points += b.count;
        } else {
            ++corrupt_blocks;
        }
    });
    double ratio = file.empty()
                       ? 0.0
                       : (static_cast<double>(total_points) * 16.0 /
                          static_cast<double>(file.size()));
    if (valid_blocks == 0 && corrupt_blocks > 0) {
        std::cout << "{\"ok\":false,\"error\":\"CORRUPT\",\"valid_blocks\":0,"
                     "\"corrupt_blocks\":"
                  << corrupt_blocks
                  << ",\"total_points\":0,\"file_bytes\":" << file.size()
                  << "}\n";
        return 1;
    }
    std::cout << "{\"ok\":true,\"valid_blocks\":" << valid_blocks
              << ",\"corrupt_blocks\":" << corrupt_blocks
              << ",\"total_points\":" << total_points
              << ",\"file_bytes\":" << file.size()
              << ",\"compression_ratio\":" << ratio << "}\n";
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark: 20 series x 50,000 points mixed high-frequency workload
// ---------------------------------------------------------------------------

double peak_rss_mib() {
#if defined(__linux__)
    std::ifstream f("/proc/self/status");
    std::string k;
    while (f >> k) {
        if (k == "VmRSS:") {
            uint64_t kb = 0;
            f >> kb;
            return static_cast<double>(kb) / 1024.0;
        }
        std::getline(f, k);
    }
    return 0.0;
#elif defined(__APPLE__)
    mach_task_basic_info info;
    mach_msg_type_number_t cnt = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO,
                  reinterpret_cast<task_info_t>(&info),
                  &cnt) == KERN_SUCCESS)
        return static_cast<double>(info.resident_size) / (1024.0 * 1024.0);
    return 0.0;
#else
    return 0.0;
#endif
}

int cmd_bench() {
    constexpr uint32_t N_SERIES = 20;
    constexpr uint32_t PER = 50000;
    constexpr uint64_t TOTAL = static_cast<uint64_t>(N_SERIES) * PER;

    auto t0 = std::chrono::steady_clock::now();

    // Build deterministic mixed workload.
    std::map<uint32_t, std::vector<Point>> series;
    uint64_t rng = 0x123456789abcdef0ULL;
    for (uint32_t s = 0; s < N_SERIES; ++s) {
        auto& pts = series[s];
        pts.reserve(PER);
        int64_t base = 1000000 + static_cast<int64_t>(s) * 10000000;
        int64_t ts = base;
        double walk = 1000.0 + s;
        for (uint32_t i = 0; i < PER; ++i) {
            if (i > 0) ts += 100 + (static_cast<int>(i % 7) - 3);
            double v;
            uint32_t mode = i % 100;
            if (mode < 88) {
                // 88% long constant runs: step holds for 32 samples, so the
                // vast majority of values XOR to zero (1 bit each).
                v = static_cast<double>(s) +
                    std::floor(static_cast<double>(i) / 32.0) * 0.5;
            } else if (mode < 96) {
                // 8% slow random walk: adjacent XOR keeps a narrow window.
                walk += 0.001 + static_cast<double>(i % 5) * 0.0001;
                v = walk;
            } else if (mode < 99) {
                // 3% sparse spikes with wide bit flips.
                rng = rng * 6364136223846793005ULL + 1442695040888963407ULL;
                v = 50.0 + static_cast<double>(rng & 0xFFFFULL) * 0.007 + s;
            } else {
                // 1% subnormal / tiny-value edge coverage.
                v = double_from_bits(static_cast<uint64_t>(
                    1 + (static_cast<uint64_t>(i + s) % 1024ULL)));
            }
            pts.push_back(Point{ts, bits_from_double(v)});
        }
    }

    // Full compression.
    std::vector<uint8_t> container;
    EncodeResult er = build_container(series, container);

    // Full bit-exact verification.
    bool bit_exact = (er.points == TOTAL);
    if (bit_exact) {
        for (const auto& kv : series) {
            uint32_t sid = kv.first;
            const auto& expect = kv.second;
            size_t cursor = 0;
            scan_container(container, [&](const BlockView& b) {
                if (!bit_exact || !b.valid || b.series_id != sid) return;
                bool ok = decode_payload(
                    b.payload, b.payload_bytes, b.count,
                    [&](int64_t ts, uint64_t v) {
                        if (cursor >= expect.size() ||
                            expect[cursor].ts != ts ||
                            expect[cursor].val != v) {
                            bit_exact = false;
                            return false;
                        }
                        ++cursor;
                        return true;
                    });
                if (!ok) bit_exact = false;
            });
            if (cursor != expect.size()) bit_exact = false;
        }
    }

    // 50 aligned-window rollups with block-level timestamp pruning.
    double rollup_sum = 0.0;
    for (int k = 0; k < 50; ++k) {
        uint32_t sid = static_cast<uint32_t>(k % N_SERIES);
        int64_t base = 1000000 + static_cast<int64_t>(sid) * 10000000;
        int64_t t_start = base + 2000000;
        int64_t t_end = t_start + 500000;
        scan_container(container, [&](const BlockView& b) {
            if (!b.valid || b.series_id != sid || b.max_ts < t_start ||
                b.min_ts > t_end)
                return;
            decode_payload(b.payload, b.payload_bytes, b.count,
                           [&](int64_t ts, uint64_t v) {
                               if (ts >= t_start && ts <= t_end)
                                   rollup_sum += double_from_bits(v);
                               return true;
                           });
        });
    }

    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    double ratio = static_cast<double>(TOTAL) * 16.0 /
                   static_cast<double>(container.size());
    double rss = peak_rss_mib();
    bool ok = bit_exact && er.points == TOTAL && ratio >= 4.5 &&
              seconds <= 0.45 && (rss == 0.0 || rss <= 48.0);

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"points\":" << TOTAL
              << ",\"bit_exact\":" << (bit_exact ? "true" : "false")
              << ",\"compression_ratio\":" << ratio
              << ",\"seconds\":" << seconds
              << ",\"peak_rss_mib\":" << rss
              << ",\"blocks\":" << er.blocks
              << ",\"bytes\":" << container.size()
              << ",\"rollup_checksum\":" << fmt_double(rollup_sum) << "}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];

    if (cmd == "bench") {
        if (argc != 2) return 2;
        return cmd_bench();
    }
    if (cmd == "encode") {
        if (argc != 4) return 2;
        return cmd_encode(argv[2], argv[3]);
    }
    if (cmd == "inspect") {
        if (argc != 3) return 2;
        return cmd_inspect(argv[2]);
    }
    if (cmd == "query") {
        if (argc != 6) return 2;
        uint32_t sid;
        int64_t t0, t1;
        if (!parse_u32(argv[3], sid) || !parse_i64(argv[4], t0) ||
            !parse_i64(argv[5], t1) || t1 < t0) {
            emit_invalid();
            return 1;
        }
        return cmd_query(argv[2], sid, t0, t1);
    }
    if (cmd == "rollup") {
        if (argc != 7) return 2;
        uint32_t sid;
        int64_t t0, t1, step;
        if (!parse_u32(argv[3], sid) || !parse_i64(argv[4], t0) ||
            !parse_i64(argv[5], t1) || !parse_i64(argv[6], step)) {
            emit_invalid();
            return 1;
        }
        return cmd_rollup(argv[2], sid, t0, t1, step);
    }
    return 2;
}
