// colscan: embedded binary columnar compressed store.
//
// Physical file layout (all integers little-endian):
//
//   HEADER:
//     magic[4] = "CLSB", u16 version, u32 cols, u32 row_groups,
//     u64 total_rows, u64 raw_bytes,
//     per column: u16 name_len, name bytes, u8 type (1=INT, 2=STR),
//     u32 hdr_crc32 (covers every preceding header byte)
//
//   ROW GROUP (repeated row_groups times):
//     u32 payload_len, payload[payload_len], u32 crc32(payload)
//   payload:
//     u32 nrows
//     per column CHUNK:
//       zone map, u8 enc_id, null mask, u32 chunk_len, chunk bytes
//       INT zonemap: u8 has_nonnull, i64 min, i64 max
//       STR zonemap: u8 has_nonnull, u32 min_len, min bytes,
//                    u32 max_len, max bytes
//
//   FOOTER:
//     u32 expected row_groups (redundant, checked)
//
// Every read is bounds-checked; every payload is CRC32 verified before
// any of its bytes are interpreted, and structural invariants (bit width
// <= 64, dictionary index bounds, run-length sums, null-mask padding) are
// re-validated during decoding so a forged-CRC file still cannot corrupt
// memory or silently produce tampered statistics.
#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <limits>
#include <map>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

#if defined(__unix__) || defined(__APPLE__)
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#endif

namespace colscan {

// ---------------------------------------------------------------- constants
static constexpr char MAGIC[4] = {'C', 'L', 'S', 'B'};
static constexpr uint16_t VERSION = 1u;
static constexpr uint32_t ROW_GROUP_CAP = 8192u;
static constexpr uint8_t TYPE_INT = 1u;
static constexpr uint8_t TYPE_STR = 2u;

// Encoding ids
static constexpr uint8_t ENC_RLE = 1u;    // run-length encoded INT values
static constexpr uint8_t ENC_RAW = 2u;    // fixed-width / length-prefixed
static constexpr uint8_t ENC_DELTA = 3u;  // delta + zigzag + bit packing
static constexpr uint8_t ENC_DICT = 4u;   // dictionary + bit-packed indices

static constexpr size_t MAX_FILE_BYTES = 1ull << 32;  // 4 GiB hard cap
static constexpr size_t MAX_NAME_LEN = 256;
static constexpr size_t MAX_STR_LEN = (1u << 20);     // 1 MiB per cell guard

// ------------------------------------------------------------- small utils
static uint32_t crc32_ieee(const uint8_t* p, size_t n) {
    static uint32_t table[256];
    static bool init = false;
    if (!init) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k)
                c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            table[i] = c;
        }
        init = true;
    }
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; ++i)
        crc = table[(crc ^ p[i]) & 0xFFu] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}

static uint64_t fnv_step(uint64_t h, uint8_t b) {
    h ^= b;
    h *= 1099511628211ULL;
    return h;
}

static uint64_t fnv_buf(uint64_t h, const char* s, size_t n) {
    for (size_t i = 0; i < n; ++i) h = fnv_step(h, static_cast<uint8_t>(s[i]));
    return h;
}

static uint8_t bits_needed(uint64_t range) {
    // Number of bits required to represent values in [0, range].
    if (range == 0) return 1;
    uint8_t b = 0;
    while ((range >> b) != 0) ++b;
    return b == 0 ? 1 : b;
}

static uint64_t zigzag_encode(int64_t v) {
    return (static_cast<uint64_t>(v) << 1)
         ^ static_cast<uint64_t>(v >> 63);
}

static int64_t zigzag_decode(uint64_t u) {
    return static_cast<int64_t>((u >> 1) ^ (~(u & 1) + 1));
}

// ------------------------------------------------------------- LE writers
static void put_u8(std::string& out, uint8_t v) { out.push_back(static_cast<char>(v)); }
static void put_u16(std::string& out, uint16_t v) {
    out.push_back(static_cast<char>(v & 0xFF));
    out.push_back(static_cast<char>((v >> 8) & 0xFF));
}
static void put_u32(std::string& out, uint32_t v) {
    for (int i = 0; i < 4; ++i) out.push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
}
static void put_u64(std::string& out, uint64_t v) {
    for (int i = 0; i < 8; ++i) out.push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
}
static void put_i64(std::string& out, int64_t v) {
    put_u64(out, static_cast<uint64_t>(v));
}
static void put_bytes(std::string& out, const void* p, size_t n) {
    out.append(static_cast<const char*>(p), n);
}

// Append a little-endian integer directly to an output stream.
static void stream_u32(std::ostream& out, uint32_t v) {
    char b[4];
    for (int i = 0; i < 4; ++i) b[i] = static_cast<char>((v >> (8 * i)) & 0xFF);
    out.write(b, 4);
}

// ------------------------------------------------------- bounds-checked view
class Reader {
public:
    Reader(const uint8_t* data, size_t size) : d_(data), end_(size), pos_(0) {}
    bool ok() const { return ok_; }
    size_t pos() const { return pos_; }
    size_t remaining() const { return end_ - pos_; }
    bool skip(size_t n) {
        if (n > remaining()) { ok_ = false; return false; }
        pos_ += n;
        return true;
    }
    bool read(uint8_t* dst, size_t n) {
        if (n > remaining()) { ok_ = false; return false; }
        std::memcpy(dst, d_ + pos_, n);
        pos_ += n;
        return true;
    }
    bool u8(uint8_t& v) {
        if (remaining() < 1) { ok_ = false; return false; }
        v = d_[pos_++];
        return true;
    }
    bool u16(uint16_t& v) {
        if (remaining() < 2) { ok_ = false; return false; }
        v = static_cast<uint16_t>(d_[pos_])
          | (static_cast<uint16_t>(d_[pos_ + 1]) << 8);
        pos_ += 2;
        return true;
    }
    bool u32(uint32_t& v) {
        if (remaining() < 4) { ok_ = false; return false; }
        v = static_cast<uint32_t>(d_[pos_])
          | (static_cast<uint32_t>(d_[pos_ + 1]) << 8)
          | (static_cast<uint32_t>(d_[pos_ + 2]) << 16)
          | (static_cast<uint32_t>(d_[pos_ + 3]) << 24);
        pos_ += 4;
        return true;
    }
    bool u64(uint64_t& v) {
        if (remaining() < 8) { ok_ = false; return false; }
        v = 0;
        for (int i = 0; i < 8; ++i)
            v |= static_cast<uint64_t>(d_[pos_ + i]) << (8 * i);
        pos_ += 8;
        return true;
    }
    bool i64(int64_t& v) {
        uint64_t u;
        if (!u64(u)) return false;
        v = static_cast<int64_t>(u);
        return true;
    }
    const uint8_t* take(size_t n) {
        if (n > remaining()) { ok_ = false; return nullptr; }
        const uint8_t* p = d_ + pos_;
        pos_ += n;
        return p;
    }

private:
    const uint8_t* d_;
    size_t end_;
    size_t pos_;
    bool ok_ = true;
};

// LSB-first bit reader over a fixed byte buffer.
class BitReader {
public:
    BitReader(const uint8_t* data, size_t bytes) : d_(data), n_(bytes) {}
    bool read(uint8_t bits, uint64_t& out) {
        if (bits > 64) return false;
        uint64_t v = 0;
        for (uint8_t i = 0; i < bits; ++i) {
            size_t bit = used_++;
            if (bit >= n_ * 8) return false;
            if ((d_[bit >> 3] >> (bit & 7)) & 1u) v |= (1ULL << i);
        }
        out = v;
        return true;
    }

private:
    const uint8_t* d_;
    size_t n_;
    size_t used_ = 0;
};

// LSB-first bit writer.
class BitWriter {
public:
    explicit BitWriter(std::string& out) : out_(out) {}
    void write(uint64_t v, uint8_t bits) {
        for (uint8_t i = 0; i < bits; ++i) {
            acc_ |= ((v >> i) & 1ULL) << acc_bits_;
            if (++acc_bits_ == 8) {
                out_.push_back(static_cast<char>(acc_ & 0xFF));
                acc_ >>= 8;
                acc_bits_ -= 8;
            }
        }
    }
    void flush() {
        if (acc_bits_ > 0) {
            out_.push_back(static_cast<char>(acc_ & 0xFF));
            acc_ = 0;
            acc_bits_ = 0;
        }
    }

private:
    std::string& out_;
    uint64_t acc_ = 0;
    uint8_t acc_bits_ = 0;
};

// ------------------------------------------------------------------ schema
struct Column {
    std::string name;
    uint8_t type = 0;  // TYPE_INT / TYPE_STR
};

struct Schema {
    std::vector<Column> cols;
    int index_of(const std::string& n) const {
        for (size_t i = 0; i < cols.size(); ++i)
            if (cols[i].name == n) return static_cast<int>(i);
        return -1;
    }
};

struct Cell {
    bool isnull = true;
    int64_t i = 0;
    std::string s;
};

// --------------------------------------------------------------- TSV parse
static bool valid_name(const std::string& n) {
    if (n.empty() || n.size() > MAX_NAME_LEN) return false;
    for (char c : n)
        if (!(std::isalnum(static_cast<unsigned char>(c)) || c == '_'))
            return false;
    return true;
}

static bool parse_int64(const std::string& t, int64_t& out) {
    if (t.empty() || t.size() > 20) return false;
    size_t k = 0;
    bool neg = false;
    if (t[0] == '+' || t[0] == '-') {
        neg = t[0] == '-';
        k = 1;
        if (t.size() == 1) return false;
    }
    uint64_t mag = 0;
    for (; k < t.size(); ++k) {
        char c = t[k];
        if (c < '0' || c > '9') return false;
        if (mag > (std::numeric_limits<uint64_t>::max() / 10)) return false;
        mag = mag * 10 + static_cast<uint64_t>(c - '0');
        if (mag > static_cast<uint64_t>(std::numeric_limits<int64_t>::max())
                      + (neg ? 1ULL : 0ULL))
            return false;
    }
    if (neg) {
        if (mag == static_cast<uint64_t>(std::numeric_limits<int64_t>::max()) + 1ULL)
            out = std::numeric_limits<int64_t>::min();
        else
            out = -static_cast<int64_t>(mag);
    } else {
        out = static_cast<int64_t>(mag);
    }
    return true;
}

static bool valid_str_value(const std::string& s) {
    if (s.size() > MAX_STR_LEN) return false;
    for (unsigned char c : s) {
        // printable ASCII only; tabs/newlines can never occur inside a field
        if (c < 0x20 || c > 0x7E) return false;
    }
    return true;
}

// Split a line by a delimiter without skipping empty fields.
static std::vector<std::string> split(const std::string& line, char sep) {
    std::vector<std::string> out;
    size_t start = 0;
    while (true) {
        size_t p = line.find(sep, start);
        if (p == std::string::npos) {
            out.push_back(line.substr(start));
            break;
        }
        out.push_back(line.substr(start, p - start));
        start = p + 1;
    }
    return out;
}

// Core streaming TSV parser. The header is parsed into `schema`; every data
// row is delivered through `on_row`. Statistics are accumulated for the
// caller. A false result means the input is malformed.
static bool parse_tsv_stream(const std::string& path, Schema& schema,
                             size_t& total_rows, size_t& raw_bytes,
                             bool (*on_row)(void*, const std::vector<Cell>&),
                             void* ctx) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return false;
    std::string line;
    if (!std::getline(in, line)) return false;
    if (!line.empty() && line.back() == '\r') line.pop_back();
    std::vector<std::string> headers = split(line, '\t');
    if (headers.empty()) return false;
    schema.cols.clear();
    for (const std::string& h : headers) {
        size_t colon = h.rfind(':');
        if (colon == std::string::npos) return false;
        Column c;
        c.name = h.substr(0, colon);
        std::string ty = h.substr(colon + 1);
        if (!valid_name(c.name)) return false;
        if (ty == "INT") c.type = TYPE_INT;
        else if (ty == "STR") c.type = TYPE_STR;
        else return false;
        if (schema.index_of(c.name) >= 0) return false;
        schema.cols.push_back(std::move(c));
    }
    const size_t ncol = schema.cols.size();
    total_rows = 0;
    raw_bytes = 0;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) {
            if (in.eof()) break;  // tolerate a single trailing blank line
            return false;
        }
        std::vector<std::string> fields = split(line, '\t');
        if (fields.size() != ncol) return false;
        std::vector<Cell> row(ncol);
        for (size_t c = 0; c < ncol; ++c) {
            const std::string& f = fields[c];
            if (f == "\\N") {
                row[c].isnull = true;
                raw_bytes += 1;  // null marker in the logical raw layout
                continue;
            }
            row[c].isnull = false;
            if (schema.cols[c].type == TYPE_INT) {
                int64_t v;
                if (!parse_int64(f, v)) return false;
                row[c].i = v;
                raw_bytes += 8;
            } else {
                if (!valid_str_value(f)) return false;
                row[c].s = f;
                raw_bytes += f.size();
            }
        }
        ++total_rows;
        if (on_row && !on_row(ctx, row)) return false;
    }
    return true;
}

// ------------------------------------------------------------- null masks
struct NullMask {
    uint32_t null_count = 0;
    std::vector<uint8_t> bits;  // bit=1 means NULL
};

static NullMask build_null_mask(const std::vector<Cell>& col) {
    NullMask m;
    m.bits.assign((col.size() + 7) / 8, 0);
    for (size_t i = 0; i < col.size(); ++i) {
        if (col[i].isnull) {
            m.bits[i >> 3] |= static_cast<uint8_t>(1u << (i & 7));
            ++m.null_count;
        }
    }
    return m;
}

static void write_null_mask(std::string& out, const NullMask& m, size_t nrows) {
    put_u32(out, m.null_count);
    size_t nb = (nrows + 7) / 8;
    put_bytes(out, m.bits.data(), nb);
}

static bool read_null_mask(Reader& r, size_t nrows, NullMask& m) {
    if (!r.u32(m.null_count)) return false;
    if (m.null_count > nrows) return false;
    size_t nb = (nrows + 7) / 8;
    const uint8_t* p = r.take(nb);
    if (!p) return false;
    m.bits.assign(p, p + nb);
    // The declared null count must equal the actual number of set bits.
    uint32_t cnt = 0;
    for (size_t i = 0; i < nrows; ++i)
        if (m.bits[i >> 3] & (1u << (i & 7))) ++cnt;
    if (cnt != m.null_count) return false;
    // Padding bits past the last real row must be zero, otherwise a
    // malformed mask could drive an out-of-range non-null index.
    for (size_t i = nrows; i < nb * 8; ++i)
        if (m.bits[i >> 3] & (1u << (i & 7))) return false;
    return true;
}

// ------------------------------------------------------- INT column codecs
static void enc_rle_int(const std::vector<int64_t>& vals, std::string& out) {
    put_u32(out, static_cast<uint32_t>(vals.size()));
    std::string body;
    size_t i = 0;
    uint32_t runs = 0;
    while (i < vals.size()) {
        size_t j = i + 1;
        while (j < vals.size() && vals[j] == vals[i]) ++j;
        put_u32(body, static_cast<uint32_t>(j - i));
        put_i64(body, vals[i]);
        ++runs;
        i = j;
    }
    put_u32(out, runs);
    put_bytes(out, body.data(), body.size());
}

static bool dec_rle_int(Reader& r, size_t expect, std::vector<int64_t>& out) {
    uint32_t total, runs;
    if (!r.u32(total) || !r.u32(runs)) return false;
    if (total != expect) return false;
    size_t got = 0;
    for (uint32_t k = 0; k < runs; ++k) {
        uint32_t len;
        int64_t v;
        if (!r.u32(len) || !r.i64(v)) return false;
        if (len == 0) return false;
        if (static_cast<uint64_t>(got) + len > total) return false;
        for (uint32_t t = 0; t < len; ++t) out.push_back(v);
        got += len;
    }
    return got == total;
}

static void enc_raw_int(const std::vector<int64_t>& vals, std::string& out) {
    put_u32(out, static_cast<uint32_t>(vals.size()));
    for (int64_t v : vals) put_i64(out, v);
}

static bool dec_raw_int(Reader& r, size_t expect, std::vector<int64_t>& out) {
    uint32_t total;
    if (!r.u32(total) || total != expect) return false;
    const uint8_t* p = r.take(static_cast<size_t>(total) * 8);
    if (!p) return false;
    out.resize(total);
    std::memcpy(out.data(), p, static_cast<size_t>(total) * 8);
    return true;
}

static bool enc_delta_int(const std::vector<int64_t>& vals, std::string& out) {
    put_u32(out, static_cast<uint32_t>(vals.size()));
    if (vals.empty()) {
        put_u8(out, 1);
        return true;
    }
    put_i64(out, vals[0]);
    std::vector<uint64_t> zz;
    zz.reserve(vals.size() - 1);
    int64_t prev = vals[0];
    for (size_t i = 1; i < vals.size(); ++i) {
        // 128-bit arithmetic eliminates signed-overflow UB.
        __int128 d = static_cast<__int128>(vals[i]) - static_cast<__int128>(prev);
        if (d > std::numeric_limits<int64_t>::max() ||
            d < std::numeric_limits<int64_t>::min())
            return false;
        zz.push_back(zigzag_encode(static_cast<int64_t>(d)));
        prev = vals[i];
    }
    uint64_t maxv = 0;
    for (uint64_t z : zz) maxv = std::max(maxv, z);
    uint8_t bits = bits_needed(maxv);
    put_u8(out, bits);
    BitWriter bw(out);
    for (uint64_t z : zz) bw.write(z, bits);
    bw.flush();
    return true;
}

static bool dec_delta_int(Reader& r, size_t expect, std::vector<int64_t>& out) {
    uint32_t total;
    if (!r.u32(total) || total != expect) return false;
    if (total == 0) {
        uint8_t bits;
        return r.u8(bits) && bits == 1;
    }
    int64_t first;
    uint8_t bits;
    if (!r.i64(first) || !r.u8(bits)) return false;
    if (bits > 64) return false;
    out.push_back(first);
    size_t need_bits = static_cast<size_t>(total - 1) * bits;
    size_t need_bytes = (need_bits + 7) / 8;
    const uint8_t* p = r.take(need_bytes);
    if (!p) return false;
    BitReader br(p, need_bytes);
    int64_t prev = first;
    for (uint32_t i = 1; i < total; ++i) {
        uint64_t z;
        if (!br.read(bits, z)) return false;
        int64_t d = zigzag_decode(z);
        __int128 v = static_cast<__int128>(prev) + static_cast<__int128>(d);
        if (v > std::numeric_limits<int64_t>::max() ||
            v < std::numeric_limits<int64_t>::min())
            return false;
        prev = static_cast<int64_t>(v);
        out.push_back(prev);
    }
    return true;
}

static bool enc_dict_int(const std::vector<int64_t>& vals, std::string& out) {
    std::unordered_map<int64_t, uint32_t> id;
    std::vector<int64_t> dict;
    std::vector<uint32_t> idx;
    idx.reserve(vals.size());
    for (int64_t v : vals) {
        auto it = id.find(v);
        if (it == id.end()) {
            if (dict.size() >= std::numeric_limits<uint32_t>::max()) return false;
            uint32_t nid = static_cast<uint32_t>(dict.size());
            id.emplace(v, nid);
            dict.push_back(v);
            idx.push_back(nid);
        } else {
            idx.push_back(it->second);
        }
    }
    put_u32(out, static_cast<uint32_t>(vals.size()));
    put_u32(out, static_cast<uint32_t>(dict.size()));
    for (int64_t v : dict) put_i64(out, v);
    uint8_t bits = bits_needed(dict.empty() ? 0 : dict.size() - 1);
    put_u8(out, bits);
    BitWriter bw(out);
    for (uint32_t x : idx) bw.write(x, bits);
    bw.flush();
    return true;
}

static bool dec_dict_int(Reader& r, size_t expect, std::vector<int64_t>& out) {
    uint32_t total, dsize;
    if (!r.u32(total) || !r.u32(dsize)) return false;
    if (total != expect) return false;
    const uint8_t* dp = r.take(static_cast<size_t>(dsize) * 8);
    if (!dp) return false;
    std::vector<int64_t> dict(dsize);
    std::memcpy(dict.data(), dp, static_cast<size_t>(dsize) * 8);
    uint8_t bits;
    if (!r.u8(bits) || bits > 64) return false;
    if (dsize > 0 && bits_needed(dsize - 1) > bits) return false;
    size_t need_bits = static_cast<size_t>(total) * bits;
    size_t need_bytes = (need_bits + 7) / 8;
    const uint8_t* ip = r.take(need_bytes);
    if (!ip) return false;
    BitReader br(ip, need_bytes);
    out.resize(total);
    for (uint32_t i = 0; i < total; ++i) {
        uint64_t x;
        if (!br.read(bits, x)) return false;
        if (x >= dsize) return false;  // out-of-range dictionary index
        out[i] = dict[static_cast<size_t>(x)];
    }
    return true;
}

// ------------------------------------------------------- STR column codecs
static void enc_raw_str(const std::vector<std::string>& vals, std::string& out) {
    put_u32(out, static_cast<uint32_t>(vals.size()));
    for (const std::string& s : vals) {
        put_u32(out, static_cast<uint32_t>(s.size()));
        put_bytes(out, s.data(), s.size());
    }
}

static bool dec_raw_str(Reader& r, size_t expect, std::vector<std::string>& out) {
    uint32_t total;
    if (!r.u32(total) || total != expect) return false;
    out.resize(total);
    for (uint32_t i = 0; i < total; ++i) {
        uint32_t len;
        if (!r.u32(len)) return false;
        if (len > MAX_STR_LEN) return false;
        const uint8_t* p = r.take(len);
        if (!p) return false;
        out[i].assign(reinterpret_cast<const char*>(p), len);
    }
    return true;
}

static bool enc_dict_str(const std::vector<std::string>& vals, std::string& out) {
    std::unordered_map<std::string, uint32_t> id;
    std::vector<const std::string*> dict;
    std::vector<uint32_t> idx;
    idx.reserve(vals.size());
    for (const std::string& v : vals) {
        auto it = id.find(v);
        if (it == id.end()) {
            if (dict.size() >= std::numeric_limits<uint32_t>::max()) return false;
            uint32_t nid = static_cast<uint32_t>(dict.size());
            id.emplace(v, nid);
            dict.push_back(&v);
            idx.push_back(nid);
        } else {
            idx.push_back(it->second);
        }
    }
    put_u32(out, static_cast<uint32_t>(vals.size()));
    put_u32(out, static_cast<uint32_t>(dict.size()));
    for (const std::string* s : dict) {
        put_u32(out, static_cast<uint32_t>(s->size()));
        put_bytes(out, s->data(), s->size());
    }
    uint8_t bits = bits_needed(dict.empty() ? 0 : dict.size() - 1);
    put_u8(out, bits);
    BitWriter bw(out);
    for (uint32_t x : idx) bw.write(x, bits);
    bw.flush();
    return true;
}

static bool dec_dict_str(Reader& r, size_t expect, std::vector<std::string>& out) {
    uint32_t total, dsize;
    if (!r.u32(total) || !r.u32(dsize)) return false;
    if (total != expect) return false;
    std::vector<std::string> dict(dsize);
    for (uint32_t i = 0; i < dsize; ++i) {
        uint32_t len;
        if (!r.u32(len) || len > MAX_STR_LEN) return false;
        const uint8_t* p = r.take(len);
        if (!p) return false;
        dict[i].assign(reinterpret_cast<const char*>(p), len);
    }
    uint8_t bits;
    if (!r.u8(bits) || bits > 64) return false;
    if (dsize > 0 && bits_needed(dsize - 1) > bits) return false;
    size_t need_bits = static_cast<size_t>(total) * bits;
    size_t need_bytes = (need_bits + 7) / 8;
    const uint8_t* ip = r.take(need_bytes);
    if (!ip) return false;
    BitReader br(ip, need_bytes);
    out.resize(total);
    for (uint32_t i = 0; i < total; ++i) {
        uint64_t x;
        if (!br.read(bits, x)) return false;
        if (x >= dsize) return false;  // out-of-range dictionary index
        out[i] = dict[static_cast<size_t>(x)];
    }
    return true;
}

// ------------------------------------------------------------- zone maps
struct ZoneMap {
    bool has_nonnull = false;
    int64_t imin = 0, imax = 0;
    std::string smin, smax;
};

static ZoneMap zonemap_of(const std::vector<Cell>& col, uint8_t type) {
    ZoneMap z;
    for (const Cell& c : col) {
        if (c.isnull) continue;
        if (!z.has_nonnull) {
            z.has_nonnull = true;
            if (type == TYPE_INT) {
                z.imin = z.imax = c.i;
            } else {
                z.smin = z.smax = c.s;
            }
        } else if (type == TYPE_INT) {
            z.imin = std::min(z.imin, c.i);
            z.imax = std::max(z.imax, c.i);
        } else {
            z.smin = std::min(z.smin, c.s);
            z.smax = std::max(z.smax, c.s);
        }
    }
    return z;
}

static void write_zonemap(std::string& out, const ZoneMap& z, uint8_t type) {
    put_u8(out, z.has_nonnull ? 1 : 0);
    if (type == TYPE_INT) {
        put_i64(out, z.imin);
        put_i64(out, z.imax);
    } else {
        put_u32(out, static_cast<uint32_t>(z.smin.size()));
        put_bytes(out, z.smin.data(), z.smin.size());
        put_u32(out, static_cast<uint32_t>(z.smax.size()));
        put_bytes(out, z.smax.data(), z.smax.size());
    }
}

static bool read_zonemap(Reader& r, uint8_t type, ZoneMap& z) {
    uint8_t hn = 0;
    if (!r.u8(hn) || hn > 1) return false;
    z.has_nonnull = hn == 1;
    if (type == TYPE_INT) {
        if (!r.i64(z.imin) || !r.i64(z.imax)) return false;
        if (z.has_nonnull && z.imin > z.imax) return false;
    } else {
        uint32_t a, b;
        if (!r.u32(a) || a > MAX_STR_LEN) return false;
        const uint8_t* p1 = r.take(a);
        if (!p1) return false;
        z.smin.assign(reinterpret_cast<const char*>(p1), a);
        if (!r.u32(b) || b > MAX_STR_LEN) return false;
        const uint8_t* p2 = r.take(b);
        if (!p2) return false;
        z.smax.assign(reinterpret_cast<const char*>(p2), b);
        if (z.has_nonnull && z.smin > z.smax) return false;
    }
    return true;
}

// --------------------------------------------- encode one column chunk
struct Chunk {
    uint8_t enc = 0;
    std::string body;
};

static bool build_int_chunk(const std::vector<Cell>& col, Chunk& ch) {
    std::vector<int64_t> vals;
    vals.reserve(col.size());
    for (const Cell& c : col)
        if (!c.isnull) vals.push_back(c.i);
    std::string rle, raw, delta, dict;
    enc_rle_int(vals, rle);
    enc_raw_int(vals, raw);
    bool delta_ok = enc_delta_int(vals, delta);
    bool dict_ok = enc_dict_int(vals, dict);
    ch.body = raw;
    ch.enc = ENC_RAW;
    if (rle.size() < ch.body.size()) { ch.body = rle; ch.enc = ENC_RLE; }
    if (delta_ok && delta.size() < ch.body.size()) { ch.body = delta; ch.enc = ENC_DELTA; }
    if (dict_ok && dict.size() < ch.body.size()) { ch.body = dict; ch.enc = ENC_DICT; }
    return true;
}

static bool build_str_chunk(const std::vector<Cell>& col, Chunk& ch) {
    std::vector<std::string> vals;
    vals.reserve(col.size());
    for (const Cell& c : col)
        if (!c.isnull) vals.push_back(c.s);
    std::string raw, dict;
    enc_raw_str(vals, raw);
    bool dict_ok = enc_dict_str(vals, dict);
    if (dict_ok && dict.size() < raw.size()) {
        ch.enc = ENC_DICT;
        ch.body = std::move(dict);
    } else {
        ch.enc = ENC_RAW;
        ch.body = std::move(raw);
    }
    return true;
}

// Decode a chunk's non-null values. `expect` is the non-null cell count.
static bool decode_int_body(uint8_t enc, Reader& r, size_t expect,
                            std::vector<int64_t>& out) {
    switch (enc) {
        case ENC_RLE: return dec_rle_int(r, expect, out);
        case ENC_RAW: return dec_raw_int(r, expect, out);
        case ENC_DELTA: return dec_delta_int(r, expect, out);
        case ENC_DICT: return dec_dict_int(r, expect, out);
        default: return false;
    }
}

static bool decode_str_body(uint8_t enc, Reader& r, size_t expect,
                            std::vector<std::string>& out) {
    switch (enc) {
        case ENC_RAW: return dec_raw_str(r, expect, out);
        case ENC_DICT: return dec_dict_str(r, expect, out);
        default: return false;
    }
}

// ---------------------------------------------------------- file writing
// Streaming writer: holds at most one row group in memory. The header is
// emitted on open() and row groups are flushed as soon as they fill, so peak
// memory stays bounded by a single ROW_GROUP_CAP-sized group.
class RowGroupWriter {
public:
    bool open(const std::string& path, const Schema& schema,
              uint32_t group_count, uint64_t total_rows, uint64_t raw_bytes) {
        ncol_ = schema.cols.size();
        schema_ = schema;
        std::string hdr;
        put_bytes(hdr, MAGIC, 4);
        put_u16(hdr, VERSION);
        put_u32(hdr, static_cast<uint32_t>(ncol_));
        put_u32(hdr, group_count);
        put_u64(hdr, total_rows);
        put_u64(hdr, raw_bytes);
        for (const Column& c : schema.cols) {
            put_u16(hdr, static_cast<uint16_t>(c.name.size()));
            put_bytes(hdr, c.name.data(), c.name.size());
            put_u8(hdr, c.type);
        }
        uint32_t hcrc = crc32_ieee(reinterpret_cast<const uint8_t*>(hdr.data()),
                                   hdr.size());
        put_u32(hdr, hcrc);
        out_.open(path, std::ios::binary | std::ios::trunc);
        if (!out_) return false;
        out_.write(hdr.data(), static_cast<std::streamsize>(hdr.size()));
        groups_written_ = 0;
        return static_cast<bool>(out_);
    }

    // Append one row (row.size() must equal the column count).
    bool add_row(const std::vector<Cell>& row) {
        cur_.insert(cur_.end(), row.begin(), row.end());
        if (cur_.size() == ncol_ * ROW_GROUP_CAP) return flush();
        return true;
    }

    bool flush() {
        if (cur_.empty()) return true;
        size_t nrows = cur_.size() / ncol_;
        std::string payload;
        put_u32(payload, static_cast<uint32_t>(nrows));
        for (size_t c = 0; c < ncol_; ++c) {
            std::vector<Cell> col(nrows);
            for (size_t i = 0; i < nrows; ++i) col[i] = cur_[i * ncol_ + c];
            ZoneMap z = zonemap_of(col, schema_.cols[c].type);
            write_zonemap(payload, z, schema_.cols[c].type);
            NullMask nm = build_null_mask(col);
            Chunk ch;
            if (schema_.cols[c].type == TYPE_INT) {
                if (!build_int_chunk(col, ch)) return false;
            } else {
                if (!build_str_chunk(col, ch)) return false;
            }
            put_u8(payload, ch.enc);
            write_null_mask(payload, nm, nrows);
            put_u32(payload, static_cast<uint32_t>(ch.body.size()));
            put_bytes(payload, ch.body.data(), ch.body.size());
        }
        uint32_t crc = crc32_ieee(reinterpret_cast<const uint8_t*>(payload.data()),
                                  payload.size());
        stream_u32(out_, static_cast<uint32_t>(payload.size()));
        out_.write(payload.data(), static_cast<std::streamsize>(payload.size()));
        char crcbuf[4];
        for (int i = 0; i < 4; ++i)
            crcbuf[i] = static_cast<char>((crc >> (8 * i)) & 0xFF);
        out_.write(crcbuf, 4);
        if (!out_) return false;
        cur_.clear();
        ++groups_written_;
        return true;
    }

    bool close(uint32_t expected_groups) {
        if (!flush()) return false;
        if (groups_written_ != expected_groups) return false;
        std::string footer;
        put_u32(footer, expected_groups);
        out_.write(footer.data(), static_cast<std::streamsize>(footer.size()));
        if (!out_) return false;
        compressed_bytes_ = static_cast<size_t>(out_.tellp());
        out_.close();
        return static_cast<bool>(out_);
    }

    size_t compressed_bytes() const { return compressed_bytes_; }

private:
    std::ofstream out_;
    Schema schema_;
    size_t ncol_ = 0;
    std::vector<Cell> cur_;
    uint32_t groups_written_ = 0;
    size_t compressed_bytes_ = 0;
};

// ---------------------------------------------------------- file reading
struct RowGroupMeta {
    size_t payload_offset = 0;
    size_t payload_len = 0;
    uint32_t nrows = 0;
    std::vector<ZoneMap> zones;
};

struct LoadedFile {
    std::vector<uint8_t> bytes;
    Schema schema;
    std::vector<RowGroupMeta> groups;
    size_t total_rows = 0;
};

static bool load_file(const std::string& path, LoadedFile& lf) {
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in) return false;
    std::streamoff sz = in.tellg();
    if (sz < 0 || static_cast<uint64_t>(sz) > MAX_FILE_BYTES) return false;
    in.seekg(0);
    lf.bytes.resize(static_cast<size_t>(sz));
    if (sz > 0 &&
        !in.read(reinterpret_cast<char*>(lf.bytes.data()), sz))
        return false;

    Reader hr(lf.bytes.data(), lf.bytes.size());
    const uint8_t* mg = hr.take(4);
    if (!mg || std::memcmp(mg, MAGIC, 4) != 0) return false;
    uint16_t ver;
    uint32_t ncol, ngroups;
    uint64_t total_rows, raw_bytes;
    if (!hr.u16(ver) || !hr.u32(ncol) || !hr.u32(ngroups) ||
        !hr.u64(total_rows) || !hr.u64(raw_bytes))
        return false;
    if (ver != VERSION) return false;
    if (ncol == 0 || ncol > 4096) return false;
    if (ngroups > (1u << 20)) return false;

    lf.schema.cols.resize(ncol);
    for (uint32_t c = 0; c < ncol; ++c) {
        uint16_t nlen;
        if (!hr.u16(nlen) || nlen == 0 || nlen > MAX_NAME_LEN) return false;
        const uint8_t* np = hr.take(nlen);
        if (!np) return false;
        std::string name(reinterpret_cast<const char*>(np), nlen);
        if (!valid_name(name)) return false;
        uint8_t ty;
        if (!hr.u8(ty) || (ty != TYPE_INT && ty != TYPE_STR)) return false;
        if (lf.schema.index_of(name) >= 0) return false;
        lf.schema.cols[c].name = std::move(name);
        lf.schema.cols[c].type = ty;
    }
    // Trailing header CRC covers every preceding header byte.
    uint32_t stored_hcrc;
    if (!hr.u32(stored_hcrc)) return false;
    size_t hdr_end = hr.pos();
    if (crc32_ieee(lf.bytes.data(), hdr_end - 4) != stored_hcrc)
        return false;

    size_t rows_seen = 0;
    lf.groups.reserve(ngroups);
    for (uint32_t g = 0; g < ngroups; ++g) {
        RowGroupMeta gm;
        uint32_t plen;
        if (!hr.u32(plen)) return false;
        if (plen == 0 || static_cast<size_t>(plen) > MAX_FILE_BYTES) return false;
        gm.payload_offset = hr.pos();
        const uint8_t* pp = hr.take(plen);
        if (!pp) return false;
        uint32_t stored_crc;
        if (!hr.u32(stored_crc)) return false;
        // Corruption is rejected before a single payload byte is interpreted.
        if (crc32_ieee(pp, plen) != stored_crc) return false;
        gm.payload_len = plen;

        Reader pr(pp, plen);
        if (!pr.u32(gm.nrows) || gm.nrows == 0 || gm.nrows > ROW_GROUP_CAP)
            return false;
        gm.zones.resize(ncol);
        for (uint32_t c = 0; c < ncol; ++c) {
            if (!read_zonemap(pr, lf.schema.cols[c].type, gm.zones[c]))
                return false;
            // Skip the chunk body (enc byte, null mask, length, body) so the
            // reader is positioned at the next column's zone map.
            uint8_t enc;
            if (!pr.u8(enc)) return false;
            NullMask skip_mask;
            if (!read_null_mask(pr, gm.nrows, skip_mask)) return false;
            uint32_t blen;
            if (!pr.u32(blen) || blen > pr.remaining()) return false;
            if (!pr.skip(blen)) return false;
        }
        if (pr.remaining() != 0) return false;
        rows_seen += gm.nrows;
        if (rows_seen > total_rows) return false;
        lf.groups.push_back(std::move(gm));
    }
    if (rows_seen != total_rows) return false;
    uint32_t footer_groups;
    if (!hr.u32(footer_groups) || footer_groups != ngroups) return false;
    if (hr.remaining() != 0) return false;  // trailing garbage rejected
    lf.total_rows = static_cast<size_t>(total_rows);
    return true;
}

// Full structural parse + decode of one row group into column vectors.
struct DecodedGroup {
    uint32_t nrows = 0;
    struct Col {
        NullMask mask;
        std::vector<int64_t> ints;
        std::vector<std::string> strs;
    };
    std::vector<Col> cols;
};

static bool decode_group(const LoadedFile& lf, size_t gi, DecodedGroup& dg) {
    const RowGroupMeta& gm = lf.groups[gi];
    Reader pr(lf.bytes.data() + gm.payload_offset, gm.payload_len);
    uint32_t nrows;
    if (!pr.u32(nrows) || nrows != gm.nrows) return false;
    dg.nrows = nrows;
    dg.cols.resize(lf.schema.cols.size());
    for (size_t c = 0; c < lf.schema.cols.size(); ++c) {
        // A DecodedGroup is reused across groups; reset every container so
        // stale values from the previous group cannot leak into this one.
        dg.cols[c].mask = NullMask();
        dg.cols[c].ints.clear();
        dg.cols[c].strs.clear();
        ZoneMap z;
        if (!read_zonemap(pr, lf.schema.cols[c].type, z)) return false;
        uint8_t enc;
        if (!pr.u8(enc)) return false;
        DecodedGroup::Col& dc = dg.cols[c];
        if (!read_null_mask(pr, nrows, dc.mask)) return false;
        uint32_t blen;
        if (!pr.u32(blen) || blen > pr.remaining()) return false;
        const uint8_t* bp = pr.take(blen);
        if (!bp) return false;
        Reader br(bp, blen);
        size_t expect = nrows - dc.mask.null_count;
        if (lf.schema.cols[c].type == TYPE_INT) {
            if (!decode_int_body(enc, br, expect, dc.ints)) return false;
        } else {
            if (enc != ENC_RAW && enc != ENC_DICT) return false;
            if (!decode_str_body(enc, br, expect, dc.strs)) return false;
        }
        if (br.remaining() != 0) return false;
        // Cross-check the declared zone map against the decoded values.
        if (z.has_nonnull) {
            if (expect == 0) return false;
            if (lf.schema.cols[c].type == TYPE_INT) {
                if (dc.ints.size() != expect) return false;
                int64_t mn = dc.ints[0], mx = dc.ints[0];
                for (int64_t v : dc.ints) {
                    mn = std::min(mn, v);
                    mx = std::max(mx, v);
                }
                if (mn != z.imin || mx != z.imax) return false;
            } else {
                if (dc.strs.size() != expect) return false;
                std::string mn = dc.strs[0], mx = dc.strs[0];
                for (const std::string& v : dc.strs) {
                    mn = std::min(mn, v);
                    mx = std::max(mx, v);
                }
                if (mn != z.smin || mx != z.smax) return false;
            }
        } else if (expect != 0) {
            return false;
        }
    }
    return pr.remaining() == 0;
}

// Reconstruct cell `col` of row `row` from a decoded column (null-aware).
static const Cell* row_cell(const DecodedGroup& dg, const Schema& schema,
                            size_t row, size_t col, Cell& scratch) {
    const DecodedGroup::Col& dc = dg.cols[col];
    if (dc.mask.bits[row >> 3] & (1u << (row & 7))) {
        scratch.isnull = true;
        return &scratch;
    }
    // index among non-null values = row - nulls-before
    size_t nb = 0;
    for (size_t r = 0; r < row; ++r)
        if (dc.mask.bits[r >> 3] & (1u << (r & 7))) ++nb;
    size_t vi = row - nb;
    scratch.isnull = false;
    if (schema.cols[col].type == TYPE_INT) {
        if (vi >= dc.ints.size()) return nullptr;
        scratch.i = dc.ints[vi];
    } else {
        if (vi >= dc.strs.size()) return nullptr;
        scratch.s = dc.strs[vi];
    }
    return &scratch;
}

// ------------------------------------------------------------- JSON utils
static std::string json_escape(const std::string& s) {
    std::string o;
    o.reserve(s.size() + 2);
    o.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"': o += "\\\""; break;
            case '\\': o += "\\\\"; break;
            case '\b': o += "\\b"; break;
            case '\f': o += "\\f"; break;
            case '\n': o += "\\n"; break;
            case '\r': o += "\\r"; break;
            case '\t': o += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    o += buf;
                } else {
                    o.push_back(static_cast<char>(c));
                }
        }
    }
    o.push_back('"');
    return o;
}

static std::string i128_to_str(__int128 v) {
    bool neg = v < 0;
    if (neg) v = -v;
    std::string s;
    do {
        s.push_back(static_cast<char>('0' + static_cast<int>(v % 10)));
        v /= 10;
    } while (v > 0);
    if (neg) s.push_back('-');
    std::reverse(s.begin(), s.end());
    return s;
}

// =============================================================== commands
static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

struct StreamEncodeCtx {
    RowGroupWriter* w;
};

static bool stream_encode_cb(void* ctx, const std::vector<Cell>& row) {
    return static_cast<StreamEncodeCtx*>(ctx)->w->add_row(row);
}

static int cmd_encode(const std::string& tsv_path, const std::string& out_path) {
    // Pass 1: validate the whole input and gather stats / group count while
    // holding no row data (callback is null).
    Schema schema;
    size_t total_rows = 0, raw_bytes = 0;
    if (!parse_tsv_stream(tsv_path, schema, total_rows, raw_bytes, nullptr, nullptr))
        return fail_invalid();
    uint32_t group_count = total_rows == 0
        ? 0u
        : static_cast<uint32_t>((total_rows + ROW_GROUP_CAP - 1) / ROW_GROUP_CAP);
    // Pass 2: re-parse and stream each row straight into a flushed group.
    RowGroupWriter writer;
    if (!writer.open(out_path, schema, group_count, total_rows, raw_bytes))
        return fail_invalid();
    StreamEncodeCtx ctx{&writer};
    size_t rows2 = 0, raw2 = 0;
    if (!parse_tsv_stream(tsv_path, schema, rows2, raw2,
                          stream_encode_cb, &ctx) ||
        !writer.close(group_count))
        return fail_invalid();
    size_t compressed = writer.compressed_bytes();
    double ratio = raw_bytes == 0
                       ? 1.0
                       : static_cast<double>(raw_bytes) /
                             static_cast<double>(compressed);
    std::cout << "{\"op\":\"encode\",\"rows\":" << total_rows
              << ",\"cols\":" << schema.cols.size()
              << ",\"row_groups\":" << group_count
              << ",\"raw_bytes\":" << raw_bytes
              << ",\"compressed_bytes\":" << compressed
              << ",\"compression_ratio\":" << ratio << "}\n";
    return 0;
}

static int cmd_decode(const std::string& bin_path) {
    LoadedFile lf;
    if (!load_file(bin_path, lf)) return fail_invalid();
    uint64_t h = 14695981039346656037ULL;
    size_t null_cells = 0;
    DecodedGroup dg;
    for (size_t gi = 0; gi < lf.groups.size(); ++gi) {
        dg = DecodedGroup();
        if (!decode_group(lf, gi, dg)) return fail_invalid();
        for (size_t r = 0; r < dg.nrows; ++r) {
            for (size_t c = 0; c < lf.schema.cols.size(); ++c) {
                Cell scratch;
                const Cell* cell = row_cell(dg, lf.schema, r, c, scratch);
                if (!cell) return fail_invalid();
                if (cell->isnull) {
                    h = fnv_buf(h, "<NULL>", 6);
                    ++null_cells;
                } else if (lf.schema.cols[c].type == TYPE_INT) {
                    std::string t = std::to_string(cell->i);
                    h = fnv_buf(h, t.data(), t.size());
                } else {
                    h = fnv_buf(h, cell->s.data(), cell->s.size());
                }
                h = fnv_step(h, 0x1f);
            }
            h = fnv_step(h, 0x0a);
        }
    }
    char hashbuf[17];
    std::snprintf(hashbuf, sizeof(hashbuf), "%016llx",
                  static_cast<unsigned long long>(h));
    std::cout << "{\"op\":\"decode\",\"valid\":true,\"rows\":" << lf.total_rows
              << ",\"cols\":" << lf.schema.cols.size()
              << ",\"row_groups\":" << lf.groups.size()
              << ",\"null_cells\":" << null_cells
              << ",\"row_hash\":\"" << hashbuf << "\"}\n";
    return 0;
}

// ----------------------------------------------------------------- queries
enum CmpOp { OP_EQ, OP_NE, OP_GE, OP_LE, OP_GT, OP_LT };

struct Predicate {
    int col = 0;
    CmpOp op = OP_EQ;
    bool val_is_str = false;
    int64_t vi = 0;
    std::string vs;
};

enum AggKind { AGG_COUNT, AGG_SUM, AGG_MIN, AGG_MAX };

struct Aggregate {
    AggKind kind = AGG_COUNT;
    int col = -1;  // -1 for COUNT *
};

struct Query {
    std::vector<Predicate> preds;
    int group_col = -1;
    Aggregate agg{AGG_COUNT, -1};
};

static bool parse_op(const std::string& t, CmpOp& op) {
    if (t == "EQ") { op = OP_EQ; return true; }
    if (t == "NE") { op = OP_NE; return true; }
    if (t == "GE") { op = OP_GE; return true; }
    if (t == "LE") { op = OP_LE; return true; }
    if (t == "GT") { op = OP_GT; return true; }
    if (t == "LT") { op = OP_LT; return true; }
    return false;
}

static bool parse_query_file(const std::string& path, const Schema& schema,
                             Query& q) {
    std::ifstream in(path);
    if (!in) return false;
    std::string line;
    int agg_count = 0, group_count = 0;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] == '#') continue;
        std::istringstream ss(line);
        std::string kw;
        ss >> kw;
        if (kw == "WHERE") {
            std::string col, op_t, val, extra;
            if (!(ss >> col >> op_t >> val) || (ss >> extra)) return false;
            int ci = schema.index_of(col);
            if (ci < 0) return false;
            CmpOp op;
            if (!parse_op(op_t, op)) return false;
            Predicate p;
            p.col = ci;
            p.op = op;
            if (schema.cols[ci].type == TYPE_INT) {
                p.val_is_str = false;
                if (!parse_int64(val, p.vi)) return false;
            } else {
                p.val_is_str = true;
                if (!valid_str_value(val)) return false;
                p.vs = val;
            }
            q.preds.push_back(std::move(p));
        } else if (kw == "GROUP_BY") {
            std::string col, extra;
            if (!(ss >> col) || (ss >> extra)) return false;
            int ci = schema.index_of(col);
            if (ci < 0) return false;
            q.group_col = ci;
            if (++group_count > 1) return false;
        } else if (kw == "AGG") {
            std::string kind_t, col_t, extra;
            if (!(ss >> kind_t >> col_t) || (ss >> extra)) return false;
            if (kind_t == "COUNT") {
                if (col_t != "*") return false;
                q.agg = {AGG_COUNT, -1};
            } else if (kind_t == "SUM" || kind_t == "MIN" || kind_t == "MAX") {
                int ci = schema.index_of(col_t);
                if (ci < 0 || schema.cols[ci].type != TYPE_INT) return false;
                q.agg = {kind_t == "SUM" ? AGG_SUM
                         : kind_t == "MIN" ? AGG_MIN : AGG_MAX, ci};
            } else {
                return false;
            }
            if (++agg_count != 1) return false;
        } else {
            return false;
        }
    }
    return agg_count == 1;
}

// ZoneMap pruning: true means the row group cannot contain any match.
static bool group_pruned(const ZoneMap& z, uint8_t type, const Predicate& p) {
    if (!z.has_nonnull) return true;  // all-null group satisfies nothing
    if (type == TYPE_INT) {
        int64_t v = p.vi;
        switch (p.op) {
            case OP_EQ: return v < z.imin || v > z.imax;
            case OP_NE: return z.imin == z.imax && z.imin == v;
            case OP_GE: return z.imax < v;
            case OP_LE: return z.imin > v;
            case OP_GT: return z.imax <= v;
            case OP_LT: return z.imin >= v;
        }
    } else {
        const std::string& v = p.vs;
        switch (p.op) {
            case OP_EQ: return v < z.smin || v > z.smax;
            case OP_NE: return z.smin == z.smax && z.smin == v;
            case OP_GE: return z.smax < v;
            case OP_LE: return z.smin > v;
            case OP_GT: return z.smax <= v;
            case OP_LT: return z.smin >= v;
        }
    }
    return false;
}

static bool eval_pred(int64_t cell, const Predicate& p) {
    switch (p.op) {
        case OP_EQ: return cell == p.vi;
        case OP_NE: return cell != p.vi;
        case OP_GE: return cell >= p.vi;
        case OP_LE: return cell <= p.vi;
        case OP_GT: return cell > p.vi;
        case OP_LT: return cell < p.vi;
    }
    return false;
}

static bool eval_pred(const std::string& cell, const Predicate& p) {
    switch (p.op) {
        case OP_EQ: return cell == p.vs;
        case OP_NE: return cell != p.vs;
        case OP_GE: return cell >= p.vs;
        case OP_LE: return cell <= p.vs;
        case OP_GT: return cell > p.vs;
        case OP_LT: return cell < p.vs;
    }
    return false;
}

struct AggState {
    bool seen = false;          // any non-null value for SUM/MIN/MAX
    __int128 sum = 0;
    int64_t mn = 0, mx = 0;
    uint64_t count = 0;         // matched rows (COUNT *)
};

struct QueryResult {
    uint64_t groups_total = 0, groups_scanned = 0, groups_skipped = 0;
    uint64_t matched_rows = 0;
    std::map<std::string, AggState> groups;  // keys kept in sorted order
};

static void agg_update(AggState& a, const Aggregate& agg, const Cell* cell) {
    ++a.count;
    if (agg.kind == AGG_SUM) {
        if (!cell->isnull) {
            a.seen = true;
            a.sum += cell->i;
        }
    } else if (agg.kind == AGG_MIN || agg.kind == AGG_MAX) {
        if (!cell->isnull) {
            if (!a.seen) {
                a.seen = true;
                a.mn = a.mx = cell->i;
            } else {
                a.mn = std::min(a.mn, cell->i);
                a.mx = std::max(a.mx, cell->i);
            }
        }
    }
}

static bool run_query(const LoadedFile& lf, const Query& q, QueryResult& res) {
    res.groups_total = lf.groups.size();
    DecodedGroup dg;
    for (size_t gi = 0; gi < lf.groups.size(); ++gi) {
        bool skip = false;
        for (const Predicate& p : q.preds) {
            if (group_pruned(lf.groups[gi].zones[p.col],
                             lf.schema.cols[p.col].type, p)) {
                skip = true;
                break;
            }
        }
        if (skip) {
            ++res.groups_skipped;
            continue;
        }
        ++res.groups_scanned;
        if (!decode_group(lf, gi, dg)) return false;

        for (uint32_t r = 0; r < dg.nrows; ++r) {
            bool match = true;
            for (const Predicate& p : q.preds) {
                Cell scratch;
                const Cell* cell = row_cell(dg, lf.schema, r, p.col, scratch);
                if (!cell) return false;
                if (cell->isnull) { match = false; break; }
                if (p.val_is_str) {
                    if (!eval_pred(cell->s, p)) { match = false; break; }
                } else if (!eval_pred(cell->i, p)) {
                    match = false;
                    break;
                }
            }
            if (!match) continue;
            ++res.matched_rows;

            Cell agg_scratch;
            const Cell* agg_cell = nullptr;
            if (q.agg.kind != AGG_COUNT) {
                agg_cell = row_cell(dg, lf.schema, r, q.agg.col, agg_scratch);
                if (!agg_cell) return false;
            }
            if (q.group_col < 0) {
                agg_update(res.groups[""], q.agg, agg_cell);
            } else {
                Cell gscratch;
                const Cell* gc = row_cell(dg, lf.schema, r, q.group_col, gscratch);
                if (!gc) return false;
                std::string key;
                if (gc->isnull) {
                    key = "<NULL>";
                } else if (lf.schema.cols[q.group_col].type == TYPE_INT) {
                    key = std::to_string(gc->i);
                } else {
                    key = gc->s;
                }
                agg_update(res.groups[key], q.agg, agg_cell);
            }
        }
    }
    return true;
}

static std::string render_agg(const AggState& a, AggKind kind) {
    switch (kind) {
        case AGG_COUNT: return std::to_string(a.count);
        case AGG_SUM: return i128_to_str(a.sum);
        case AGG_MIN:
            return a.seen ? std::to_string(a.mn) : std::string("null");
        case AGG_MAX:
            return a.seen ? std::to_string(a.mx) : std::string("null");
    }
    return "0";
}

static int cmd_query(const std::string& bin_path, const std::string& q_path) {
    LoadedFile lf;
    if (!load_file(bin_path, lf)) return fail_invalid();
    Query q;
    if (!parse_query_file(q_path, lf.schema, q)) return fail_invalid();
    QueryResult res;
    if (!run_query(lf, q, res)) return fail_invalid();

    std::ostringstream os;
    os << "{\"op\":\"query\",\"groups_total\":" << res.groups_total
       << ",\"groups_scanned\":" << res.groups_scanned
       << ",\"groups_skipped\":" << res.groups_skipped
       << ",\"matched_rows\":" << res.matched_rows << ",\"result\":";
    if (q.group_col < 0) {
        auto it = res.groups.find("");
        if (it == res.groups.end())
            os << (q.agg.kind == AGG_COUNT ? "0" : "null");
        else
            os << render_agg(it->second, q.agg.kind);
    } else {
        os << "{";
        bool first = true;
        for (const auto& kv : res.groups) {
            if (!first) os << ",";
            first = false;
            os << json_escape(kv.first) << ":"
               << render_agg(kv.second, q.agg.kind);
        }
        os << "}";
    }
    os << "}\n";
    std::cout << os.str();
    return 0;
}

// ------------------------------------------------------------------- bench
static uint64_t splitmix64(uint64_t& x) {
    x += 0x9E3779B97F4A7C15ULL;
    uint64_t z = x;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static long peak_rss_mib() {
#if defined(__unix__) || defined(__APPLE__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return -1;
    long rss = ru.ru_maxrss;
#if defined(__APPLE__)
    return rss / (1024l * 1024l);  // ru_maxrss is bytes on macOS
#else
    return rss / 1024l;            // KiB on Linux
#endif
#else
    return -1;
#endif
}

static double now_seconds() {
#if defined(__unix__) || defined(__APPLE__)
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return static_cast<double>(ts.tv_sec) + ts.tv_nsec / 1e9;
#else
    return static_cast<double>(std::clock()) / CLOCKS_PER_SEC;
#endif
}

static int cmd_bench() {
    static constexpr size_t N = 1'000'000;
    const std::string tmp_path = "colscan_bench_tmp.colbin";

    // Deterministic dataset:
    //   ts:INT monotonic; tenant:STR 12 tenants; status:INT small enum;
    //   amount:INT negative jumps / nulls / long constant runs.
    Schema schema;
    schema.cols = {{"ts", TYPE_INT}, {"tenant", TYPE_STR},
                   {"status", TYPE_INT}, {"amount", TYPE_INT}};

    // 20 high-selectivity windows on ts (~3k rows each out of 1m),
    // alternating COUNT / SUM / MIN / MAX over amount.
    static constexpr size_t NQ = 20;
    struct BQ {
        uint64_t lo, hi;
        AggKind kind;
    };
    std::vector<BQ> bqs(NQ);
    for (size_t k = 0; k < NQ; ++k) {
        bqs[k].lo = 1000 + k * 50000;
        bqs[k].hi = bqs[k].lo + 2997;
        bqs[k].kind = static_cast<AggKind>(AGG_COUNT + (k % 4));
    }
    std::vector<uint64_t> exp_count(NQ, 0);
    std::vector<__int128> exp_sum(NQ, 0);
    std::vector<int64_t> exp_mn(NQ, 0), exp_mx(NQ, 0);
    std::vector<bool> exp_seen(NQ, false);

    double t0 = now_seconds();
    uint32_t group_count = static_cast<uint32_t>(
        (N + ROW_GROUP_CAP - 1) / ROW_GROUP_CAP);

    // Pre-compute the logical raw byte count (deterministic, no row storage)
    // so the file header can carry the exact figure before streaming starts.
    size_t raw_bytes_calc = 0;
    {
        uint64_t r0 = 0xC015CAFEULL;
        for (size_t i = 0; i < N; ++i) {
            size_t tlen = 8;
            std::string tname = "tenant_" + std::to_string(splitmix64(r0) % 12);
            splitmix64(r0);  // status draw mirrors the generation loop
            raw_bytes_calc += tlen + tname.size() + 8 + 1;
        }
    }
    RowGroupWriter writer;
    if (!writer.open(tmp_path, schema, group_count,
                     static_cast<uint64_t>(N), raw_bytes_calc)) {
        std::remove(tmp_path.c_str());
        return fail_invalid();
    }
    uint64_t rng = 0xC015CAFEULL;
    int64_t run_remaining = 0;
    int64_t run_value = 0;
    for (size_t i = 0; i < N; ++i) {
        Cell ts_c, tenant_c, status_c, amount_c;
        int64_t ts = 1000 + static_cast<int64_t>(i) * 3;
        ts_c.isnull = false;
        ts_c.i = ts;
        tenant_c.isnull = false;
        tenant_c.s = "tenant_" + std::to_string(splitmix64(rng) % 12);
        status_c.isnull = false;
        status_c.i = static_cast<int64_t>(splitmix64(rng) % 5);
        if (i % 17 == 0) {
            amount_c.isnull = true;
        } else {
            amount_c.isnull = false;
            if (run_remaining == 0) {
                uint64_t pick = splitmix64(rng) % 3;
                if (pick == 0) {
                    run_value = static_cast<int64_t>(splitmix64(rng) % 2000) - 1000;
                    run_remaining = 200 + static_cast<int64_t>(splitmix64(rng) % 600);
                } else if (pick == 1) {
                    run_value = static_cast<int64_t>(splitmix64(rng) % 10000) - 5000;
                    run_remaining = 1;
                } else {
                    run_value = (i % 2 == 0 ? 42 : -42);
                    run_remaining = 50 + static_cast<int64_t>(splitmix64(rng) % 150);
                }
            }
            amount_c.i = run_value;
            --run_remaining;
        }

        for (size_t k = 0; k < NQ; ++k) {
            if (static_cast<uint64_t>(ts) >= bqs[k].lo &&
                static_cast<uint64_t>(ts) <= bqs[k].hi) {
                ++exp_count[k];
                if (!amount_c.isnull) {
                    exp_sum[k] += amount_c.i;
                    if (!exp_seen[k]) {
                        exp_seen[k] = true;
                        exp_mn[k] = exp_mx[k] = amount_c.i;
                    } else {
                        exp_mn[k] = std::min(exp_mn[k], amount_c.i);
                        exp_mx[k] = std::max(exp_mx[k], amount_c.i);
                    }
                }
            }
        }

        // Stream the row straight into a flushed row group: only one
        // ROW_GROUP_CAP-sized buffer is ever resident.
        std::vector<Cell> row = {ts_c, tenant_c, status_c, amount_c};
        if (!writer.add_row(row)) {
            std::remove(tmp_path.c_str());
            return fail_invalid();
        }
    }
    if (!writer.close(group_count)) {
        std::remove(tmp_path.c_str());
        return fail_invalid();
    }
    size_t compressed = writer.compressed_bytes();

    LoadedFile lf;
    if (!load_file(tmp_path, lf)) {
        std::remove(tmp_path.c_str());
        return fail_invalid();
    }

    uint64_t total_scanned = 0, total_skipped = 0, total_matched = 0;
    bool results_ok = true;
    for (size_t k = 0; k < NQ; ++k) {
        Query q;
        Predicate p1;
        p1.col = 0;
        p1.op = OP_GE;
        p1.vi = static_cast<int64_t>(bqs[k].lo);
        q.preds.push_back(p1);
        Predicate p2;
        p2.col = 0;
        p2.op = OP_LE;
        p2.vi = static_cast<int64_t>(bqs[k].hi);
        q.preds.push_back(p2);
        q.agg.kind = bqs[k].kind;
        q.agg.col = 3;  // amount (unused for COUNT)
        QueryResult res;
        if (!run_query(lf, q, res)) {
            std::remove(tmp_path.c_str());
            return fail_invalid();
        }
        total_scanned += res.groups_scanned;
        total_skipped += res.groups_skipped;
        total_matched += res.matched_rows;
        if (res.matched_rows != exp_count[k]) results_ok = false;
        auto it = res.groups.find("");
        if (it == res.groups.end()) {
            results_ok = false;
            continue;
        }
        const AggState& a = it->second;
        switch (bqs[k].kind) {
            case AGG_COUNT:
                if (a.count != exp_count[k]) results_ok = false;
                break;
            case AGG_SUM:
                if (a.sum != exp_sum[k]) results_ok = false;
                break;
            case AGG_MIN:
                if (a.seen != exp_seen[k] ||
                    (a.seen && a.mn != exp_mn[k]))
                    results_ok = false;
                break;
            case AGG_MAX:
                if (a.seen != exp_seen[k] ||
                    (a.seen && a.mx != exp_mx[k]))
                    results_ok = false;
                break;
        }
    }

    double secs = now_seconds() - t0;
    double ratio = static_cast<double>(raw_bytes_calc) /
                   static_cast<double>(compressed);
    double skip_ratio = static_cast<double>(total_skipped) /
                        static_cast<double>(total_scanned + total_skipped);
    long rss = peak_rss_mib();
    bool ok = results_ok && total_matched > 0 && ratio >= 3.0 &&
              skip_ratio >= 0.85 && secs <= 0.55 && rss >= 0 && rss <= 64;
    std::remove(tmp_path.c_str());
    std::cout << "{\"op\":\"bench\",\"ok\":" << (ok ? "true" : "false")
              << ",\"rows\":" << N
              << ",\"queries\":20"
              << ",\"raw_bytes\":" << raw_bytes_calc
              << ",\"compressed_bytes\":" << compressed
              << ",\"compression_ratio\":" << ratio
              << ",\"skip_ratio\":" << skip_ratio
              << ",\"matched_rows\":" << total_matched
              << ",\"seconds\":" << secs
              << ",\"peak_rss_mib\":" << rss << "}\n";
    return ok ? 0 : 1;
}

}  // namespace colscan

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    using namespace colscan;
    if (cmd == "encode" && argc == 4) return cmd_encode(argv[2], argv[3]);
    if (cmd == "decode" && argc == 3) return cmd_decode(argv[2]);
    if (cmd == "query" && argc == 4) return cmd_query(argv[2], argv[3]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
    return 2;
}
