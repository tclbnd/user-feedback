// hpackmux — zero-dependency, stateful multi-frame HPACK encoder/decoder.
//
// Implements the hpackmux container/JSONL protocol documented in README.md and
// the RFC 7541 (HPACK) subset required by that protocol:
//   * 61-entry static table + FIFO-byte-billed dynamic table with eviction
//   * RFC 7541 section 5.1 variable-length integers (strict uint32 / continuation)
//   * RFC 7541 Appendix B full 257-symbol canonical Huffman codec with strict
//     EOS / padding / truncation validation
//   * multi-frame shared compression context, dynamic table size updates that
//     may only precede header fields, never-index sensitive fields that never
//     touch the shared dynamic table
//   * strict rejection of every malformed/truncated/over-referenced stream
//
// Build:  c++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -o hpackmux src/hpackmux.cpp
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>
#include <vector>
#include <sys/resource.h>

#include "huff_table.inc"

namespace hpm {

using Bytes = std::vector<uint8_t>;

// Any protocol / input / CLI violation is reported uniformly as INVALID.
struct Fail {};

[[noreturn]] static void fail() { throw Fail(); }

static void printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    std::cout.flush();
}

// ---------------------------------------------------------------------------
// Checksums
// ---------------------------------------------------------------------------
static uint64_t fnv1a64(const uint8_t* p, size_t n) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < n; ++i) {
        h ^= static_cast<uint64_t>(p[i]);
        h *= 0x100000001b3ULL;
    }
    return h;
}

static std::string hex16(uint64_t x) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx",
                  static_cast<unsigned long long>(x));
    return std::string(buf);
}

static uint64_t fnvText(const std::string& s) {
    return fnv1a64(reinterpret_cast<const uint8_t*>(s.data()), s.size());
}

// ---------------------------------------------------------------------------
// Minimal strict JSON parser (only the JSONL dialect used by the protocol)
// ---------------------------------------------------------------------------
struct JVal {
    enum Type { NUL, BOOL, INT, DOUBLE, STR, ARR, OBJ } type = NUL;
    bool b = false;
    long long i = 0;
    double d = 0.0;
    std::string s;
    std::vector<JVal> a;
    std::vector<std::pair<std::string, JVal>> o;

    const JVal* find(const std::string& key) const {
        for (const auto& kv : o)
            if (kv.first == key) return &kv.second;
        return nullptr;
    }
};

class JsonParser {
public:
    explicit JsonParser(const std::string& text) : t_(text) {}

    JVal parse() {
        skipWs();
        JVal v = parseValue();
        skipWs();
        if (p_ != t_.size()) fail();
        return v;
    }

private:
    const std::string& t_;
    size_t p_ = 0;

    bool eof() const { return p_ >= t_.size(); }
    char peek() const { return t_[p_]; }
    char get() { return t_[p_++]; }

    void skipWs() {
        while (p_ < t_.size()) {
            char c = t_[p_];
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') ++p_;
            else break;
        }
    }

    static int hexVal(char c) {
        if (c >= '0' && c <= '9') return c - '0';
        if (c >= 'a' && c <= 'f') return c - 'a' + 10;
        if (c >= 'A' && c <= 'F') return c - 'A' + 10;
        return -1;
    }

    uint32_t parseHex4() {
        uint32_t v = 0;
        for (int k = 0; k < 4; ++k) {
            if (eof()) fail();
            int h = hexVal(get());
            if (h < 0) fail();
            v = (v << 4) | static_cast<uint32_t>(h);
        }
        return v;
    }

    static void appendUtf8(std::string& out, uint32_t cp) {
        if (cp < 0x80) {
            out.push_back(static_cast<char>(cp));
        } else if (cp < 0x800) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp < 0x10000) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    std::string parseString() {
        if (eof() || get() != '"') fail();
        std::string out;
        while (!eof()) {
            char c = get();
            if (c == '"') return out;
            if (static_cast<unsigned char>(c) < 0x20) fail();  // raw control
            if (c != '\\') {
                out.push_back(c);
                continue;
            }
            if (eof()) fail();
            char e = get();
            switch (e) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    uint32_t cp = parseHex4();
                    if (cp >= 0xD800 && cp <= 0xDBFF) {
                        if (eof() || get() != '\\' || eof() || get() != 'u') fail();
                        uint32_t lo = parseHex4();
                        if (lo < 0xDC00 || lo > 0xDFFF) fail();
                        cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
                        fail();  // lone low surrogate
                    }
                    appendUtf8(out, cp);
                    break;
                }
                default: fail();
            }
        }
        fail();  // unterminated string
    }

    JVal parseNumber() {
        size_t start = p_;
        if (!eof() && peek() == '-') ++p_;
        if (eof()) fail();
        if (peek() == '0') {
            ++p_;
        } else if (peek() >= '1' && peek() <= '9') {
            while (!eof() && peek() >= '0' && peek() <= '9') ++p_;
        } else {
            fail();
        }
        bool isFloat = false;
        if (!eof() && peek() == '.') {
            isFloat = true;
            ++p_;
            if (eof() || peek() < '0' || peek() > '9') fail();
            while (!eof() && peek() >= '0' && peek() <= '9') ++p_;
        }
        if (!eof() && (peek() == 'e' || peek() == 'E')) {
            isFloat = true;
            ++p_;
            if (!eof() && (peek() == '+' || peek() == '-')) ++p_;
            if (eof() || peek() < '0' || peek() > '9') fail();
            while (!eof() && peek() >= '0' && peek() <= '9') ++p_;
        }
        std::string tok = t_.substr(start, p_ - start);
        JVal v;
        if (isFloat) {
            v.type = JVal::DOUBLE;
            v.d = std::stod(tok);
        } else {
            v.type = JVal::INT;
            long long x = 0;
            bool neg = tok[0] == '-';
            size_t k = neg ? 1 : 0;
            for (; k < tok.size(); ++k) {
                int dig = tok[k] - '0';
                if (x > (std::numeric_limits<long long>::max() - dig) / 10) fail();
                x = x * 10 + dig;
            }
            v.i = neg ? -x : x;
        }
        return v;
    }

    JVal parseArray() {
        if (get() != '[') fail();
        JVal v;
        v.type = JVal::ARR;
        skipWs();
        if (!eof() && peek() == ']') { ++p_; return v; }
        while (true) {
            skipWs();
            v.a.push_back(parseValue());
            skipWs();
            if (eof()) fail();
            char c = get();
            if (c == ',') continue;
            if (c == ']') return v;
            fail();
        }
    }

    JVal parseObject() {
        if (get() != '{') fail();
        JVal v;
        v.type = JVal::OBJ;
        skipWs();
        if (!eof() && peek() == '}') { ++p_; return v; }
        while (true) {
            skipWs();
            if (eof() || peek() != '"') fail();
            std::string key = parseString();
            skipWs();
            if (eof() || get() != ':') fail();
            skipWs();
            JVal val = parseValue();
            v.o.emplace_back(std::move(key), std::move(val));
            skipWs();
            if (eof()) fail();
            char c = get();
            if (c == ',') continue;
            if (c == '}') return v;
            fail();
        }
    }

    JVal parseValue() {
        skipWs();
        if (eof()) fail();
        char c = peek();
        if (c == '"') { JVal v; v.type = JVal::STR; v.s = parseString(); return v; }
        if (c == '{') return parseObject();
        if (c == '[') return parseArray();
        if (c == 't') {
            if (t_.compare(p_, 4, "true") != 0) fail();
            p_ += 4; JVal v; v.type = JVal::BOOL; v.b = true; return v;
        }
        if (c == 'f') {
            if (t_.compare(p_, 5, "false") != 0) fail();
            p_ += 5; JVal v; v.type = JVal::BOOL; v.b = false; return v;
        }
        if (c == 'n') {
            if (t_.compare(p_, 4, "null") != 0) fail();
            p_ += 4; return JVal();
        }
        if (c == '-' || (c >= '0' && c <= '9')) return parseNumber();
        fail();
    }
};

static JVal parseJson(const std::string& text) {
    return JsonParser(text).parse();
}

// Standard JSON escaping for decoded/output header byte strings.
static std::string jsonEscape(const std::string& in) {
    std::string out;
    out.reserve(in.size() + 2);
    for (unsigned char c : in) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

// ---------------------------------------------------------------------------
// RFC 7541 section 5.1 variable-length integers
// ---------------------------------------------------------------------------
// Decode the integer whose first prefix byte was already consumed into
// `first`; `pos` points just after that byte. Enforces the uint32 ceiling and
// the maximum of 7 continuation bytes mandated by the protocol contract.
static uint64_t decodeVarintFirst(uint8_t first, int pfx, const Bytes& b,
                                 size_t& pos) {
    uint64_t mask = (1ULL << pfx) - 1;
    uint64_t v = static_cast<uint64_t>(first) & mask;
    if (v < mask) return v;  // prefix value did not fill the prefix
    int cont = 0;
    unsigned shift = 0;
    for (;;) {
        if (pos >= b.size()) fail();  // truncated continuation
        uint8_t c = b[pos++];
        ++cont;
        if (cont > 7) fail();  // more than 7 continuation bytes
        uint64_t add = static_cast<uint64_t>(c & 0x7fU) << shift;
        v += add;
        if (v > 0xFFFFFFFFULL) fail();  // exceeds uint32_t
        if (!(c & 0x80U)) return v;
        shift += 7;
    }
}

static uint64_t readVarint(const Bytes& b, size_t& pos, int pfx) {
    if (pos >= b.size()) fail();
    uint8_t first = b[pos++];
    return decodeVarintFirst(first, pfx, b, pos);
}

// `tag` supplies the fixed high bits of the first byte (e.g. 0x80 indexed).
static void writeVarint(Bytes& out, uint32_t value, int pfx, uint8_t tag) {
    uint32_t mask = (1U << pfx) - 1;
    if (value < mask) {
        out.push_back(static_cast<uint8_t>(tag | value));
        return;
    }
    out.push_back(static_cast<uint8_t>(tag | mask));
    uint32_t rem = value - mask;
    while (rem >= 0x80U) {
        out.push_back(static_cast<uint8_t>((rem & 0x7fU) | 0x80U));
        rem >>= 7;
    }
    out.push_back(static_cast<uint8_t>(rem));
}

// ---------------------------------------------------------------------------
// RFC 7541 Appendix B canonical Huffman codec (table in huff_table.inc)
// ---------------------------------------------------------------------------
struct HuffNode {
    int child[2];
    int sym;  // -1 for internal nodes, 0..256 for leaves (256 == EOS)
    HuffNode() : child{-1, -1}, sym(-1) {}
};

static const std::vector<HuffNode>& huffTrie() {
    static const std::vector<HuffNode> trie = [] {
        std::vector<HuffNode> t;
        t.emplace_back();
        for (int sym = 0; sym < 257; ++sym) {
            uint32_t code = kHuffCode[sym];
            int len = kHuffLen[sym];
            int node = 0;
            for (int k = len - 1; k >= 0; --k) {
                int bit = static_cast<int>((code >> k) & 1U);
                if (t[node].child[bit] < 0) {
                    t[node].child[bit] = static_cast<int>(t.size());
                    t.emplace_back();
                }
                node = t[node].child[bit];
            }
            t[node].sym = sym;
        }
        return t;
    }();
    return trie;
}

// Encode a byte string using the canonical Huffman code, MSB first, padding
// the final partial byte with 1-bits as required by RFC 7541.
static void huffEncodeAppend(const std::string& s, Bytes& out) {
    uint64_t bitbuf = 0;
    int bitlen = 0;
    for (unsigned char ch : s) {
        uint32_t code = kHuffCode[ch];
        int len = kHuffLen[ch];
        bitbuf = (bitbuf << len) | code;
        bitlen += len;
        while (bitlen >= 8) {
            bitlen -= 8;
            out.push_back(static_cast<uint8_t>((bitbuf >> bitlen) & 0xffULL));
            bitbuf &= (bitlen ? ((1ULL << bitlen) - 1) : 0ULL);
        }
    }
    if (bitlen > 0) {
        uint8_t pad = static_cast<uint8_t>((1U << (8 - bitlen)) - 1U);
        out.push_back(static_cast<uint8_t>((bitbuf << (8 - bitlen)) | pad));
    }
}

// Strict Huffman decode. Rejects EOS(256), a leftover partial code whose
// padding is longer than 7 bits or contains a zero (i.e. padding not all ones).
static std::string huffDecode(const std::string& in) {
    const std::vector<HuffNode>& trie = huffTrie();
    std::string out;
    out.reserve(in.size());
    int node = 0;
    size_t bitPos = 0;
    size_t lastSymbolEnd = 0;
    for (unsigned char byte : in) {
        for (int k = 7; k >= 0; --k) {
            int bit = (byte >> k) & 1;
            int nxt = trie[node].child[bit];
            if (nxt < 0) fail();  // impossible on the canonical full tree
            node = nxt;
            ++bitPos;
            if (trie[node].sym >= 0) {
                int sym = trie[node].sym;
                if (sym == 256) fail();  // EOS symbol forbidden in header data
                out.push_back(static_cast<char>(static_cast<unsigned char>(sym)));
                node = 0;
                lastSymbolEnd = bitPos;
            }
        }
    }
    size_t totalBits = in.size() * 8;
    if (node != 0) {
        size_t padBits = totalBits - lastSymbolEnd;
        if (padBits > 7) fail();  // trailing partial code / padding too long
        for (size_t bp = lastSymbolEnd; bp < totalBits; ++bp) {
            size_t byteIdx = bp / 8;
            int bitIdx = 7 - static_cast<int>(bp % 8);
            if (((static_cast<unsigned char>(in[byteIdx]) >> bitIdx) & 1U) == 0)
                fail();  // padding bits must all be 1
        }
    }
    return out;
}

// Encode a literal string with the H flag, choosing Huffman only when it is
// strictly smaller (never inflates the wire).
static void encodeString(Bytes& out, const std::string& s, bool useHuffman) {
    if (s.size() > 0xFFFFFFFFULL) fail();
    if (useHuffman) {
        Bytes h;
        huffEncodeAppend(s, h);
        if (h.size() < s.size()) {
            writeVarint(out, static_cast<uint32_t>(h.size()), 7, 0x80);
            out.insert(out.end(), h.begin(), h.end());
            return;
        }
    }
    writeVarint(out, static_cast<uint32_t>(s.size()), 7, 0x00);
    out.insert(out.end(), s.begin(), s.end());
}

static std::string readString(const Bytes& b, size_t& pos) {
    if (pos >= b.size()) fail();
    uint8_t first = b[pos++];
    bool huff = (first & 0x80U) != 0;
    uint64_t len = decodeVarintFirst(first, 7, b, pos);
    if (len > b.size() - pos) fail();  // string payload truncated
    std::string s(reinterpret_cast<const char*>(b.data() + pos),
                  static_cast<size_t>(len));
    pos += static_cast<size_t>(len);
    if (huff) s = huffDecode(s);
    return s;
}

// ---------------------------------------------------------------------------
// RFC 7541 Appendix A static table (indices 1..61)
// ---------------------------------------------------------------------------
struct StaticEntry {
    const char* name;
    const char* value;
};

static const StaticEntry kStatic[61] = {
    {":authority", ""},
    {":method", "GET"},
    {":method", "POST"},
    {":path", "/"},
    {":path", "/index.html"},
    {":scheme", "http"},
    {":scheme", "https"},
    {":status", "200"},
    {":status", "204"},
    {":status", "206"},
    {":status", "304"},
    {":status", "400"},
    {":status", "404"},
    {":status", "500"},
    {"accept-charset", ""},
    {"accept-encoding", "gzip, deflate"},
    {"accept-language", ""},
    {"accept-ranges", ""},
    {"accept", ""},
    {"access-control-allow-origin", ""},
    {"age", ""},
    {"allow", ""},
    {"authorization", ""},
    {"cache-control", ""},
    {"content-disposition", ""},
    {"content-encoding", ""},
    {"content-language", ""},
    {"content-length", ""},
    {"content-location", ""},
    {"content-range", ""},
    {"content-type", ""},
    {"cookie", ""},
    {"date", ""},
    {"etag", ""},
    {"expect", ""},
    {"expires", ""},
    {"from", ""},
    {"host", ""},
    {"if-match", ""},
    {"if-modified-since", ""},
    {"if-none-match", ""},
    {"if-range", ""},
    {"if-unmodified-since", ""},
    {"last-modified", ""},
    {"link", ""},
    {"location", ""},
    {"max-forwards", ""},
    {"proxy-authenticate", ""},
    {"proxy-authorization", ""},
    {"range", ""},
    {"referer", ""},
    {"refresh", ""},
    {"retry-after", ""},
    {"server", ""},
    {"set-cookie", ""},
    {"strict-transport-security", ""},
    {"transfer-encoding", ""},
    {"user-agent", ""},
    {"vary", ""},
    {"via", ""},
    {"www-authenticate", ""},
};

// ---------------------------------------------------------------------------
// Shared compression context (one session across all frames)
// ---------------------------------------------------------------------------
struct DEntry {
    std::string name;
    std::string value;
    size_t entryBytes() const { return name.size() + value.size() + 32; }
};

struct Context {
    uint32_t cap;      // negotiated upper bound (--max-table-size)
    uint32_t curMax;   // current dynamic table capacity after size updates
    std::deque<DEntry> dyn;  // front == newest (HPACK index 62)
    size_t dynBytes = 0;

    explicit Context(uint32_t maxCap) : cap(maxCap), curMax(maxCap) {}

    bool lookup(uint32_t idx, std::string& name, std::string& value) const {
        if (idx >= 1 && idx <= 61) {
            name = kStatic[idx - 1].name;
            value = kStatic[idx - 1].value;
            return true;
        }
        if (idx >= 62) {
            size_t k = static_cast<size_t>(idx - 62);
            if (k < dyn.size()) {
                name = dyn[k].name;
                value = dyn[k].value;
                return true;
            }
        }
        return false;
    }

    // Return the HPACK index of an exact (name,value) match, or 0.
    uint32_t findExact(const std::string& name, const std::string& value) const {
        for (uint32_t i = 1; i <= 61; ++i) {
            if (kStatic[i - 1].name == name && kStatic[i - 1].value == value)
                return i;
        }
        for (size_t k = 0; k < dyn.size(); ++k) {
            if (dyn[k].name == name && dyn[k].value == value)
                return static_cast<uint32_t>(62 + k);
        }
        return 0;
    }

    // Return an index whose entry carries `name` (smallest index preferred),
    // or 0 when the name is entirely unknown.
    uint32_t findName(const std::string& name) const {
        for (uint32_t i = 1; i <= 61; ++i) {
            if (kStatic[i - 1].name == name) return i;
        }
        for (size_t k = 0; k < dyn.size(); ++k) {
            if (dyn[k].name == name)
                return static_cast<uint32_t>(62 + k);
        }
        return 0;
    }

    void setCapacity(uint32_t v) {
        curMax = v;
        while (dynBytes > curMax && !dyn.empty()) {
            dynBytes -= dyn.back().entryBytes();
            dyn.pop_back();
        }
        if (dynBytes > curMax) fail();  // unreachable for well-formed accounting
    }

    void insert(const std::string& name, const std::string& value) {
        size_t es = name.size() + value.size() + 32;
        if (es > curMax) {
            // RFC 7541 section 4.4: an entry larger than the table is never
            // inserted; the whole dynamic table is emptied and the header is
            // still emitted/returned normally.
            dyn.clear();
            dynBytes = 0;
            return;
        }
        while (dynBytes + es > curMax && !dyn.empty()) {
            dynBytes -= dyn.back().entryBytes();  // evict oldest
            dyn.pop_back();
        }
        dyn.push_front(DEntry{name, value});
        dynBytes += es;
    }
};

// ---------------------------------------------------------------------------
// Protocol model
// ---------------------------------------------------------------------------
struct HIn {
    std::string name;
    std::string value;
    int mode = 0;  // 0 indexed, 1 no_index, 2 never_index
};

struct FrameIn {
    std::vector<HIn> headers;
    std::vector<uint32_t> resizes;
};

struct HOut {
    std::string name;
    std::string value;
    bool neverIndex = false;
};

struct FrameOut {
    std::vector<HOut> headers;
};

struct Stats {
    uint64_t frames = 0;
    uint64_t headers = 0;
    uint64_t neverIndexed = 0;
    uint64_t rawBytes = 0;
    uint64_t wireBytes = 0;
    size_t dynEntries = 0;
    size_t dynBytes = 0;
};

static void appendFrame(Bytes& wire, const Bytes& block) {
    if (block.size() > 0xFFFFFFFFULL) fail();
    uint32_t len = static_cast<uint32_t>(block.size());
    wire.push_back(static_cast<uint8_t>((len >> 24) & 0xff));
    wire.push_back(static_cast<uint8_t>((len >> 16) & 0xff));
    wire.push_back(static_cast<uint8_t>((len >> 8) & 0xff));
    wire.push_back(static_cast<uint8_t>(len & 0xff));
    wire.insert(wire.end(), block.begin(), block.end());
}

// Encode a complete JSONL model into the multi-frame binary container.
static Bytes encodeModel(const std::vector<FrameIn>& frames, uint32_t cap,
                         bool useHuffman, Stats& st) {
    Context ctx(cap);
    Bytes wire;
    for (const FrameIn& fr : frames) {
        Bytes block;
        // Capacity updates are emitted first, in order, and applied before any
        // header field so eviction accounting matches the decoder.
        for (uint32_t r : fr.resizes) {
            writeVarint(block, r, 5, 0x20);  // 001xxxxx
            ctx.setCapacity(r);
        }
        for (const HIn& h : fr.headers) {
            st.rawBytes += static_cast<uint64_t>(h.name.size() + h.value.size());
            if (h.mode == 2) {
                // Never-indexed literal (0001xxxx): never inserted.
                uint32_t ni = ctx.findName(h.name);
                writeVarint(block, ni, 4, 0x10);
                if (ni == 0) encodeString(block, h.name, useHuffman);
                encodeString(block, h.value, useHuffman);
            } else if (h.mode == 1) {
                // Non-indexed literal (0000xxxx): never inserted.
                uint32_t ni = ctx.findName(h.name);
                writeVarint(block, ni, 4, 0x00);
                if (ni == 0) encodeString(block, h.name, useHuffman);
                encodeString(block, h.value, useHuffman);
            } else {
                uint32_t exact = ctx.findExact(h.name, h.value);
                if (exact != 0) {
                    writeVarint(block, exact, 7, 0x80);  // 1xxxxxxx
                } else {
                    uint32_t ni = ctx.findName(h.name);
                    writeVarint(block, ni, 6, 0x40);  // 01xxxxxx
                    if (ni == 0) encodeString(block, h.name, useHuffman);
                    encodeString(block, h.value, useHuffman);
                    ctx.insert(h.name, h.value);  // incremental indexing
                }
            }
        }
        appendFrame(wire, block);
        ++st.frames;
        st.headers += fr.headers.size();
    }
    st.wireBytes = wire.size();
    st.dynEntries = ctx.dyn.size();
    st.dynBytes = ctx.dynBytes;
    return wire;
}

// Decode one HPACK header block with a shared context.
static void decodeBlock(const Bytes& b, Context& ctx, FrameOut& out) {
    size_t pos = 0;
    bool sawHeader = false;
    while (pos < b.size()) {
        uint8_t tag = b[pos];
        if (tag & 0x80U) {
            // Indexed header field.
            uint64_t idx = readVarint(b, pos, 7);
            if (idx == 0 || idx > 0xFFFFFFFFULL) fail();
            std::string name, value;
            if (!ctx.lookup(static_cast<uint32_t>(idx), name, value)) fail();
            out.headers.push_back(HOut{name, value, false});
            sawHeader = true;
        } else if ((tag & 0xE0U) == 0x20U) {
            // Dynamic table size update: only legal at block start.
            if (sawHeader) fail();
            uint64_t v = readVarint(b, pos, 5);
            if (v > ctx.cap || v > 0xFFFFFFFFULL) fail();
            ctx.setCapacity(static_cast<uint32_t>(v));
        } else if ((tag & 0xC0U) == 0x40U) {
            // Incremental indexing literal (01xxxxxx).
            uint64_t ni = readVarint(b, pos, 6);
            std::string name;
            if (ni != 0) {
                std::string refValue;
                if (!ctx.lookup(static_cast<uint32_t>(ni), name, refValue)) fail();
            } else {
                name = readString(b, pos);
            }
            std::string value = readString(b, pos);
            out.headers.push_back(HOut{name, value, false});
            ctx.insert(name, value);
            sawHeader = true;
        } else if ((tag & 0xF0U) == 0x00U) {
            // Non-indexed literal (0000xxxx).
            uint64_t ni = readVarint(b, pos, 4);
            std::string name;
            if (ni != 0) {
                std::string refValue;
                if (!ctx.lookup(static_cast<uint32_t>(ni), name, refValue)) fail();
            } else {
                name = readString(b, pos);
            }
            std::string value = readString(b, pos);
            out.headers.push_back(HOut{name, value, false});
            sawHeader = true;
        } else if ((tag & 0xF0U) == 0x10U) {
            // Never-indexed literal (0001xxxx).
            uint64_t ni = readVarint(b, pos, 4);
            std::string name;
            if (ni != 0) {
                std::string refValue;
                if (!ctx.lookup(static_cast<uint32_t>(ni), name, refValue)) fail();
            } else {
                name = readString(b, pos);
            }
            std::string value = readString(b, pos);
            out.headers.push_back(HOut{name, value, true});
            sawHeader = true;
        } else {
            fail();  // impossible classification
        }
    }
}

// Parse the multi-frame container and decode every block in one session.
static std::vector<FrameOut> decodeContainer(const Bytes& file, Context& ctx) {
    std::vector<FrameOut> frames;
    size_t pos = 0;
    while (pos < file.size()) {
        if (file.size() - pos < 4) fail();  // residual < 4 bytes
        uint32_t frameLen =
            (static_cast<uint32_t>(file[pos]) << 24) |
            (static_cast<uint32_t>(file[pos + 1]) << 16) |
            (static_cast<uint32_t>(file[pos + 2]) << 8) |
            static_cast<uint32_t>(file[pos + 3]);
        pos += 4;
        if (static_cast<uint64_t>(frameLen) > file.size() - pos) fail();
        Bytes block(file.begin() + static_cast<std::ptrdiff_t>(pos),
                   file.begin() + static_cast<std::ptrdiff_t>(pos + frameLen));
        pos += frameLen;
        FrameOut fo;
        decodeBlock(block, ctx, fo);
        frames.push_back(std::move(fo));
    }
    return frames;
}

static std::string toJsonl(const std::vector<FrameOut>& frames, Stats& st) {
    std::string out;
    for (const FrameOut& f : frames) {
        out += "{\"headers\":[";
        for (size_t i = 0; i < f.headers.size(); ++i) {
            const HOut& h = f.headers[i];
            if (i != 0) out.push_back(',');
            out += "{\"name\":\"";
            out += jsonEscape(h.name);
            out += "\",\"value\":\"";
            out += jsonEscape(h.value);
            out += "\",\"never_index\":";
            out += h.neverIndex ? "true" : "false";
            out.push_back('}');
            ++st.headers;
            if (h.neverIndex) ++st.neverIndexed;
        }
        out += "]}\n";
        ++st.frames;
    }
    return out;
}

// ---------------------------------------------------------------------------
// File IO
// ---------------------------------------------------------------------------
static std::string readTextFile(const std::string& path) {
    std::ifstream f(path, std::ios::binary | std::ios::ate);
    if (!f) fail();
    std::streamsize n = f.tellg();
    if (n < 0) fail();
    std::string s(static_cast<size_t>(n), '\0');
    f.seekg(0);
    if (n > 0 && !f.read(&s[0], n)) fail();
    if (f.bad()) fail();
    return s;
}

static Bytes readBytesFile(const std::string& path) {
    std::string s = readTextFile(path);
    return Bytes(s.begin(), s.end());
}

static void writeTextFile(const std::string& path, const std::string& data) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    if (!f) fail();
    if (!data.empty()) f.write(data.data(), static_cast<std::streamsize>(data.size()));
    if (!f) fail();
    f.close();
    if (!f) fail();
}

static void writeBytesFile(const std::string& path, const Bytes& data) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    if (!f) fail();
    if (!data.empty())
        f.write(reinterpret_cast<const char*>(data.data()),
                static_cast<std::streamsize>(data.size()));
    if (!f) fail();
    f.close();
    if (!f) fail();
}

static bool parseSizeArg(const std::string& s, uint32_t& out) {
    if (s.empty()) return false;
    uint64_t v = 0;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
        v = v * 10 + static_cast<uint64_t>(c - '0');
        if (v > 1048576ULL) return false;
    }
    out = static_cast<uint32_t>(v);
    return true;
}

// ---------------------------------------------------------------------------
// JSONL input parsing for encode
// ---------------------------------------------------------------------------
static std::vector<FrameIn> parseJsonlInput(const std::string& text, uint32_t maxCap) {
    std::vector<FrameIn> frames;
    size_t i = 0;
    while (i < text.size()) {
        size_t j = text.find('\n', i);
        std::string line = (j == std::string::npos) ? text.substr(i)
                                                    : text.substr(i, j - i);
        i = (j == std::string::npos) ? text.size() : j + 1;
        if (!line.empty() && line.back() == '\r') line.pop_back();
        bool blank = true;
        for (char c : line)
            if (c != ' ' && c != '\t' && c != '\r') { blank = false; break; }
        if (blank) continue;

        JVal root = parseJson(line);
        if (root.type != JVal::OBJ) fail();
        const JVal* hs = root.find("headers");
        if (hs == nullptr || hs->type != JVal::ARR) fail();

        FrameIn fr;
        for (const JVal& hv : hs->a) {
            if (hv.type != JVal::OBJ) fail();
            const JVal* nm = hv.find("name");
            const JVal* vl = hv.find("value");
            if (nm == nullptr || nm->type != JVal::STR) fail();
            if (vl == nullptr || vl->type != JVal::STR) fail();
            HIn h;
            h.name = nm->s;
            h.value = vl->s;
            h.mode = 0;
            if (const JVal* md = hv.find("mode")) {
                if (md->type != JVal::STR) fail();
                if (md->s == "indexed") h.mode = 0;
                else if (md->s == "no_index") h.mode = 1;
                else if (md->s == "never_index") h.mode = 2;
                else fail();
            }
            fr.headers.push_back(std::move(h));
        }
        if (const JVal* rs = root.find("resizes")) {
            if (rs->type != JVal::ARR) fail();
            for (const JVal& rv : rs->a) {
                if (rv.type != JVal::INT || rv.i < 0 || rv.i > 1048576) fail();
                if (static_cast<uint64_t>(rv.i) > maxCap) fail();
                fr.resizes.push_back(static_cast<uint32_t>(rv.i));
            }
        }
        frames.push_back(std::move(fr));
    }
    return frames;
}

// ---------------------------------------------------------------------------
// Benchmark / adversarial self-test
// ---------------------------------------------------------------------------
struct XorShift64 {
    uint64_t x = 0x9e3779b97f4a7c15ULL;
    uint64_t next() {
        uint64_t z = x;
        z ^= z << 13;
        z ^= z >> 7;
        z ^= z << 17;
        x = z;
        return x;
    }
};

static uint64_t mix64(uint64_t x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

static long peakRssBytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#ifdef __APPLE__
    return static_cast<long>(ru.ru_maxrss);  // macOS reports bytes
#else
    return static_cast<long>(ru.ru_maxrss) * 1024L;  // Linux reports KiB
#endif
}

// The sixteen adversarial byte streams (full container files), each mapping
// to a distinct protocol attack class from the specification.
static std::vector<Bytes> buildMalformedCases() {
    auto frame = [](const Bytes& block) {
        Bytes f;
        appendFrame(f, block);
        return f;
    };
    std::vector<Bytes> cases;

    cases.push_back(Bytes{0x00, 0x00});  // 1: residual < 4 bytes
    {  // 2: declared frame length beyond EOF
        Bytes c(4 + 1, 0);
        c[0] = 0; c[1] = 0; c[2] = 0; c[3] = 100;
        c[4] = 0x80;
        cases.push_back(std::move(c));
    }
    cases.push_back(frame(Bytes{0x40, 0x01, 'a'}));                 // 3 truncated literal name
    cases.push_back(frame(Bytes{0x80}));                            // 4 indexed index 0
    cases.push_back(frame(Bytes{0xBF}));                            // 5 indexed OOB (63)
    cases.push_back(frame(Bytes{0xFF, 0x80, 0x80, 0x80, 0x80,
                               0x80, 0x80, 0x80, 0x01}));          // 6 >7 continuation
    cases.push_back(frame(Bytes{0xFF, 0xFF, 0xFF, 0xFF,
                               0xFF, 0x0F}));                       // 7 uint32 overflow
    cases.push_back(frame(Bytes{0x00, 0x01, 'a', 0x84,
                               0xFF, 0xFF, 0xFF, 0xFF}));          // 8 Huffman EOS
    cases.push_back(frame(Bytes{0x40, 0x01, 'a', 0x81, 0x00}));    // 9 bad Huffman padding
    cases.push_back(frame(Bytes{0x82, 0x20}));                      // 10 size update after header
    cases.push_back(frame(Bytes{0x3F, 0xE2, 0x1F}));                // 11 size 4097 > cap 4096
    cases.push_back(frame(Bytes{0x7E, 0x00}));                      // 12 name index 62 OOB
    cases.push_back(frame(Bytes{0x40, 0x01, 'a', 0x85, 'A', 'B'}));// 13 string truncated
    cases.push_back(frame(Bytes{0x3F, 0xFF, 0xFF, 0xFF,
                               0xFF, 0x0F}));                       // 14 size int overflow
    cases.push_back(frame(Bytes{0x40, 0x7F}));                      // 15 varint continuation truncated
    cases.push_back(frame(Bytes{0x00, 0x01, 'a', 0x82,
                               0xFF, 0xFF}));                       // 16 Huffman truncated long code
    return cases;
}

static bool streamRejected(const Bytes& file, uint32_t cap) {
    try {
        Context ctx(cap);
        auto frames = decodeContainer(file, ctx);
        (void)frames;
        return false;
    } catch (const Fail&) {
        return true;
    }
}

static int cmdBench(int argc, char** argv) {
    (void)argc; (void)argv;
    auto t0 = std::chrono::steady_clock::now();

    const uint32_t CAP = 4096;
    const int FRAME_COUNT = 2000;

    // Small rotating pools keep the shared dynamic table hot so repeated
    // business headers collapse to a single indexed byte after warm-up, while
    // the per-frame unique sensitive tokens and periodic oversized headers
    // still exercise literal / never-index / §4.4 paths.
    const char* hosts[] = {"api.example.com", "gw.internal",
                           "cdn.hpackmux.test", "edge.loopback.io"};
    const char* tenants[] = {"tenant-a", "tenant-b", "tenant-c",
                             "tenant-d", "tenant-e", "tenant-f"};
    const char* paths[] = {"/", "/v1/users", "/healthz", "/search"};
    const char* agents[] = {"hpackmux-bench/1.0", "MeshAgent/2.4",
                           "Go-http-client/1.1", "curl/8.7.1"};

    std::vector<FrameIn> model;
    model.reserve(FRAME_COUNT);

    for (int f = 0; f < FRAME_COUNT; ++f) {
        FrameIn fr;
        bool giant = (f % 50 == 0);
        if (giant) {
            fr.resizes.push_back(0);
            fr.resizes.push_back(128);  // force the oversized-entry path
        } else if (f % 11 == 0) {
            static const uint32_t cycle[] = {4096, 2048, 1024, 512};
            fr.resizes.push_back(cycle[(f / 11) & 3]);
        } else if (f % 50 == 1) {
            fr.resizes.push_back(4096);  // restore after the giant shrink
        }

        auto add = [&](const std::string& n, const std::string& v, int mode) {
            fr.headers.push_back(HIn{n, v, mode});
        };

        add(":method", (f % 3 == 0) ? "POST" : "GET", 0);
        add(":scheme", "https", 0);
        add(":path", paths[f % 4], 0);
        add(":authority", hosts[f % 4], 0);

        char tok[24];
        std::snprintf(tok, sizeof(tok), "Bearer %012llx",
                      static_cast<unsigned long long>(
                          mix64(static_cast<uint64_t>(f) + 1) & 0xffffffffffffULL));
        add("authorization", tok, 2);  // sensitive: never indexed

        add("x-tenant", tenants[f % 6], 0);

        char trace[16];
        std::snprintf(trace, sizeof(trace), "trace-%02d", f % 16);
        add("x-trace-id", trace, 0);

        char req[12];
        std::snprintf(req, sizeof(req), "req-%02d", f % 8);
        add("x-request-id", req, 0);

        add("user-agent", agents[f % 4], 0);

        if (giant) {
            // Highly repetitive ~1.2 KiB value: compresses well under Huffman
            // yet is far larger than the 128-byte capacity forced in this frame.
            std::string big;
            const std::string phrase = "payload-0123456789-";
            big.reserve(phrase.size() * 60);
            for (int k = 0; k < 60; ++k) big += phrase;
            add("x-big-payload", big, 0);
        }
        model.push_back(std::move(fr));
    }

    // Pass 1: encode -> container -> decode with a fresh shared context.
    Stats es1;
    Bytes wire1 = encodeModel(model, CAP, true, es1);
    Context dc1(CAP);
    std::vector<FrameOut> decoded1 = decodeContainer(wire1, dc1);
    Stats ds1;
    std::string jsonl1 = toJsonl(decoded1, ds1);

    // Per-frame, per-field consistency, including never_index fidelity and the
    // oversized-header / state-continuation behaviour.
    if (decoded1.size() != model.size()) fail();
    for (size_t f = 0; f < model.size(); ++f) {
        const FrameIn& fi = model[f];
        const FrameOut& fo = decoded1[f];
        if (fo.headers.size() != fi.headers.size()) fail();
        for (size_t h = 0; h < fi.headers.size(); ++h) {
            const HIn& a = fi.headers[h];
            const HOut& b = fo.headers[h];
            if (b.name != a.name || b.value != a.value) fail();
            bool expectNever = (a.mode == 2);
            if (b.neverIndex != expectNever) fail();
        }
    }
    if (ds1.headers != es1.headers || ds1.headers < 16000) fail();
    if (ds1.neverIndexed != static_cast<uint64_t>(FRAME_COUNT)) fail();

    // Pass 2: deterministic re-encode/decide; checksums must be identical.
    Stats es2;
    Bytes wire2 = encodeModel(model, CAP, true, es2);
    Context dc2(CAP);
    std::vector<FrameOut> decoded2 = decodeContainer(wire2, dc2);
    Stats ds2;
    std::string jsonl2 = toJsonl(decoded2, ds2);
    if (wire1 != wire2 || jsonl1 != jsonl2) fail();
    std::string cs1 = hex16(fnvText(jsonl1));
    std::string cs2 = hex16(fnvText(jsonl2));
    if (cs1 != cs2) fail();

    // All sixteen adversarial streams must be rejected, each independently.
    std::vector<Bytes> mal = buildMalformedCases();
    if (mal.size() != 16) fail();
    int rejected = 0;
    for (const Bytes& c : mal) {
        if (streamRejected(c, CAP)) ++rejected;
    }
    if (rejected != 16) fail();

    double ratio = static_cast<double>(es1.wireBytes) /
                   static_cast<double>(es1.rawBytes);
    if (!(ratio <= 0.55)) fail();

    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    long rss = peakRssBytes();

    char ratioBuf[32];
    char secBuf[32];
    std::snprintf(ratioBuf, sizeof(ratioBuf), "%.6f", ratio);
    std::snprintf(secBuf, sizeof(secBuf), "%.6f", seconds);

    std::cout << "{\"ok\":true,\"frames\":" << FRAME_COUNT
              << ",\"headers\":" << ds1.headers
              << ",\"rejected_malformed\":" << rejected
              << ",\"compression_ratio\":" << ratioBuf
              << ",\"checksum\":\"" << cs1 << "\""
              << ",\"seconds\":" << secBuf
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    std::cout.flush();
    return 0;
}

// ---------------------------------------------------------------------------
// CLI commands
// ---------------------------------------------------------------------------
static int cmdEncode(int argc, char** argv) {
    std::string inPath, outPath;
    uint32_t maxSize = 4096;
    bool huffman = false;
    bool haveSize = false;
    for (int i = 2; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--huffman") {
            huffman = true;
        } else if (a == "--max-table-size") {
            if (i + 1 >= argc) fail();
            if (!parseSizeArg(argv[i + 1], maxSize)) fail();
            haveSize = true;
            ++i;
        } else if (a.rfind("--max-table-size=", 0) == 0) {
            if (!parseSizeArg(a.substr(17), maxSize)) fail();
            haveSize = true;
        } else if (a.rfind("--", 0) == 0) {
            fail();  // unknown option
        } else if (inPath.empty()) {
            inPath = a;
        } else if (outPath.empty()) {
            outPath = a;
        } else {
            fail();  // extra positional argument
        }
    }
    (void)haveSize;
    if (inPath.empty() || outPath.empty()) fail();

    std::string text = readTextFile(inPath);
    std::vector<FrameIn> frames = parseJsonlInput(text, maxSize);
    Stats st;
    Bytes wire = encodeModel(frames, maxSize, huffman, st);
    std::string checksum = hex16(fnv1a64(wire.data(), wire.size()));
    writeBytesFile(outPath, wire);  // only reached after full success

    std::cout << "{\"op\":\"encode\",\"ok\":true"
              << ",\"frames\":" << st.frames
              << ",\"headers\":" << st.headers
              << ",\"raw_bytes\":" << st.rawBytes
              << ",\"wire_bytes\":" << st.wireBytes
              << ",\"dyn_entries\":" << st.dynEntries
              << ",\"dyn_bytes\":" << st.dynBytes
              << ",\"checksum\":\"" << checksum << "\"}\n";
    std::cout.flush();
    return 0;
}

static int cmdDecode(int argc, char** argv) {
    std::string inPath, outPath;
    uint32_t maxSize = 4096;
    for (int i = 2; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--max-table-size") {
            if (i + 1 >= argc) fail();
            if (!parseSizeArg(argv[i + 1], maxSize)) fail();
            ++i;
        } else if (a.rfind("--max-table-size=", 0) == 0) {
            if (!parseSizeArg(a.substr(17), maxSize)) fail();
        } else if (a.rfind("--", 0) == 0) {
            fail();  // decode accepts no other flags (incl. --huffman)
        } else if (inPath.empty()) {
            inPath = a;
        } else if (outPath.empty()) {
            outPath = a;
        } else {
            fail();
        }
    }
    if (inPath.empty() || outPath.empty()) fail();

    Bytes file = readBytesFile(inPath);
    Context ctx(maxSize);
    std::vector<FrameOut> frames = decodeContainer(file, ctx);
    Stats st;
    std::string jsonl = toJsonl(frames, st);
    std::string checksum = hex16(fnvText(jsonl));
    writeTextFile(outPath, jsonl);  // only reached after full validation

    std::cout << "{\"op\":\"decode\",\"ok\":true"
              << ",\"frames\":" << st.frames
              << ",\"headers\":" << st.headers
              << ",\"dyn_entries\":" << ctx.dyn.size()
              << ",\"dyn_bytes\":" << ctx.dynBytes
              << ",\"never_indexed\":" << st.neverIndexed
              << ",\"checksum\":\"" << checksum << "\"}\n";
    std::cout.flush();
    return 0;
}

}  // namespace hpm

int main(int argc, char** argv) {
    try {
        if (argc < 2) {
            hpm::printInvalid();
            return 1;
        }
        std::string cmd = argv[1];
        if (cmd == "encode") return hpm::cmdEncode(argc, argv);
        if (cmd == "decode") return hpm::cmdDecode(argc, argv);
        if (cmd == "bench") {
            if (argc > 2) hpm::fail();  // bench takes no arguments
            return hpm::cmdBench(argc, argv);
        }
        hpm::printInvalid();
        return 1;
    } catch (const hpm::Fail&) {
        hpm::printInvalid();
        return 1;
    } catch (const std::exception&) {
        hpm::printInvalid();
        return 1;
    } catch (...) {
        hpm::printInvalid();
        return 1;
    }
}

