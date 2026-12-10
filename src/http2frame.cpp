#include <cstdint>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

// Full implementation: HTTP/2 framing (RFC 7540), HPACK (RFC 7541) with the
// 61-entry static table plus a FIFO dynamic table, and a byte-at-a-time
// incremental parsing state machine with strict flow-control validation.

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#if defined(__APPLE__) && defined(__MACH__)
#include <mach/mach.h>  // task_info for resident memory
#else
#include <sys/resource.h>
#endif

namespace {

// ---------------------------------------------------------------------------
// Protocol error codes surfaced through the CLI.
// ---------------------------------------------------------------------------
enum class Err {
    OK = 0,
    PROTOCOL,      // PROTOCOL_ERROR
    COMPRESSION,   // COMPRESSION_ERROR
    FLOW_CONTROL,  // FLOW_CONTROL_ERROR
    STREAM_CLOSED, // STREAM_CLOSED
    FRAME_SIZE,    // FRAME_SIZE_ERROR
    INVALID,       // bad parameter / I-O (exit code 2 at the CLI layer)
};

const char* err_name(Err e) {
    switch (e) {
        case Err::OK:            return "OK";
        case Err::PROTOCOL:      return "PROTOCOL_ERROR";
        case Err::COMPRESSION:   return "COMPRESSION_ERROR";
        case Err::FLOW_CONTROL:  return "FLOW_CONTROL_ERROR";
        case Err::STREAM_CLOSED: return "STREAM_CLOSED";
        case Err::FRAME_SIZE:    return "FRAME_SIZE_ERROR";
        case Err::INVALID:       return "INVALID";
    }
    return "INVALID";
}

int fail_err(const char* code) {
    std::cout << "{\"error\":\"" << code << "\"}\n";
    return 1;
}

// ---------------------------------------------------------------------------
// RFC 7541 section 5.1: integer representation with an N-bit prefix.
// ---------------------------------------------------------------------------
void enc_int(uint64_t value, unsigned prefix_bits, uint8_t top,
             std::string& out) {
    const uint64_t max_prefix = (uint64_t(1) << prefix_bits) - 1;
    if (value < max_prefix) {
        out.push_back(static_cast<char>(top |
                                        static_cast<uint8_t>(value)));
        return;
    }
    out.push_back(static_cast<char>(top |
                                    static_cast<uint8_t>(max_prefix)));
    value -= max_prefix;
    while (value >= 128) {
        out.push_back(static_cast<char>((value % 128) + 128));
        value /= 128;
    }
    out.push_back(static_cast<char>(value));
}

// Decode a prefix integer; pos advances past the consumed bytes.
Err dec_int(const uint8_t* data, size_t end, size_t& pos,
            unsigned prefix_bits, uint64_t& out) {
    if (pos >= end) return Err::COMPRESSION;
    const uint64_t max_prefix = (uint64_t(1) << prefix_bits) - 1;
    uint64_t value = data[pos] & static_cast<uint8_t>(max_prefix);
    if (value < max_prefix) {
        ++pos;
        out = value;
        return Err::OK;
    }
    // Multi-byte form, RFC 7541 section 5.1 pseudocode: the prefix holds
    // max_prefix; continuation byte k contributes its low 7 bits at
    // multiplier 128^k (M = 0, 7, 14, ...).
    unsigned shift = 0;
    for (;;) {
        ++pos;
        if (pos >= end) return Err::COMPRESSION;  // truncated continuation
        const uint8_t b = data[pos];
        const uint64_t digit = b & 0x7FU;
        if (shift >= 64) return Err::COMPRESSION;
        if (shift > 0 && digit != 0 && (digit >> (64 - shift)) != 0)
            return Err::COMPRESSION;  // bits shifted out -> overflow
        const uint64_t add = digit << shift;
        if (value > std::numeric_limits<uint64_t>::max() - add)
            return Err::COMPRESSION;
        value += add;
        if ((b & 0x80U) == 0) {
            ++pos;
            break;
        }
        shift += 7;
    }
    out = value;
    return Err::OK;
}

// RFC 7541 section 5.2: string literal. Huffman coding is never produced
// (H=0) and explicitly rejected on the decode path.
void enc_string(std::string_view s, std::string& out) {
    enc_int(s.size(), 7, 0x00, out);
    out.append(s.data(), s.size());
}

Err dec_string(const uint8_t* data, size_t end, size_t& pos,
               std::string_view& sv) {
    if (pos >= end) return Err::COMPRESSION;
    if (data[pos] & 0x80U) return Err::COMPRESSION;  // H=1 unsupported
    uint64_t len;
    Err e = dec_int(data, end, pos, 7, len);
    if (e != Err::OK) return e;
    if (len > end - pos) return Err::COMPRESSION;    // truncated string
    sv = std::string_view(reinterpret_cast<const char*>(data + pos),
                          static_cast<size_t>(len));
    pos += static_cast<size_t>(len);
    return Err::OK;
}

// ---------------------------------------------------------------------------
// RFC 7541 Appendix A: the 61-entry static table.
// ---------------------------------------------------------------------------
struct HpName { const char* name; const char* value; };
constexpr std::array<HpName, 61> kStatic = {{
    {":authority", ""},                    // 1
    {":method", "GET"},                    // 2
    {":method", "POST"},                   // 3
    {":path", "/"},                        // 4
    {":path", "/index.html"},              // 5
    {":scheme", "http"},                   // 6
    {":scheme", "https"},                  // 7
    {":status", "200"},                    // 8
    {":status", "204"},                    // 9
    {":status", "206"},                    // 10
    {":status", "304"},                    // 11
    {":status", "400"},                    // 12
    {":status", "404"},                    // 13
    {":status", "500"},                    // 14
    {"accept-charset", ""},                // 15
    {"accept-encoding", "gzip, deflate"},  // 16
    {"accept-language", ""},               // 17
    {"accept-ranges", ""},                 // 18
    {"accept", ""},                        // 19
    {"access-control-allow-origin", ""},   // 20
    {"age", ""},                           // 21
    {"allow", ""},                         // 22
    {"authorization", ""},                 // 23
    {"cache-control", ""},                 // 24
    {"content-disposition", ""},           // 25
    {"content-encoding", ""},              // 26
    {"content-language", ""},             // 27
    {"content-length", ""},               // 28
    {"content-location", ""},             // 29
    {"content-range", ""},                // 30
    {"content-type", ""},                 // 31
    {"cookie", ""},                       // 32
    {"date", ""},                         // 33
    {"etag", ""},                         // 34
    {"expect", ""},                       // 35
    {"expires", ""},                      // 36
    {"from", ""},                         // 37
    {"host", ""},                         // 38
    {"if-match", ""},                     // 39
    {"if-modified-since", ""},            // 40
    {"if-none-match", ""},                // 41
    {"if-range", ""},                     // 42
    {"if-unmodified-since", ""},          // 43
    {"last-modified", ""},                // 44
    {"link", ""},                         // 45
    {"location", ""},                     // 46
    {"max-forwards", ""},                 // 47
    {"proxy-authenticate", ""},           // 48
    {"proxy-authorization", ""},          // 49
    {"range", ""},                        // 50
    {"referer", ""},                      // 51
    {"refresh", ""},                      // 52
    {"retry-after", ""},                  // 53
    {"server", ""},                       // 54
    {"set-cookie", ""},                   // 55
    {"strict-transport-security", ""},    // 56
    {"transfer-encoding", ""},            // 57
    {"user-agent", ""},                   // 58
    {"vary", ""},                         // 59
    {"via", ""},                          // 60
    {"www-authenticate", ""},             // 61
}};

struct DynEntry {
    std::string name;
    std::string value;
    size_t cost() const { return 32 + name.size() + value.size(); }
};

// ---------------------------------------------------------------------------
// HPACK encoder: FIFO dynamic table (RFC 7541 section 4).
// ---------------------------------------------------------------------------
class HpackEncoder {
public:
    explicit HpackEncoder(size_t max_cap = 4096)
        : max_capacity_(max_cap), cur_size_(0) {}

    void set_max_capacity(size_t cap) {
        max_capacity_ = cap;
        evict_fit();
        pending_update_ = true;  // section 4.2: signal at next block start
    }

    std::string encode_block(
            const std::vector<std::pair<std::string, std::string>>& hdrs) {
        std::string block;
        if (pending_update_) {
            enc_int(max_capacity_, 5, 0x20, block);  // 001 prefix
            pending_update_ = false;
        }
        for (const auto& kv : hdrs) encode_one(kv.first, kv.second, block);
        return block;
    }

    size_t table_size() const { return cur_size_; }
    size_t max_capacity() const { return max_capacity_; }

private:
    // front() is the oldest entry; the newest lives at back() and owns the
    // lowest dynamic index (62).
    std::vector<DynEntry> dynamic_;
    size_t max_capacity_;
    size_t cur_size_;
    bool pending_update_ = false;

    void evict_fit() {
        while (cur_size_ > max_capacity_ && !dynamic_.empty()) {
            cur_size_ -= dynamic_.front().cost();
            dynamic_.erase(dynamic_.begin());
        }
    }

    void add_entry(const std::string& name, const std::string& value) {
        DynEntry e{name, value};
        const size_t cost = e.cost();
        if (cost > max_capacity_) {
            // Section 4.4: an oversized entry empties the table.
            dynamic_.clear();
            cur_size_ = 0;
            return;
        }
        while (!dynamic_.empty() && cur_size_ + cost > max_capacity_) {
            cur_size_ -= dynamic_.front().cost();
            dynamic_.erase(dynamic_.begin());
        }
        cur_size_ += cost;
        dynamic_.push_back(std::move(e));
    }

    void encode_one(const std::string& name, const std::string& value,
                    std::string& block) {
        // 1) exact static match -> indexed header field (0x80, 7-bit prefix)
        for (size_t i = 0; i < kStatic.size(); ++i) {
            if (name == kStatic[i].name && value == kStatic[i].value) {
                enc_int(i + 1, 7, 0x80, block);
                return;
            }
        }
        // 2) exact dynamic match
        for (size_t i = 0; i < dynamic_.size(); ++i) {
            const DynEntry& e = dynamic_[dynamic_.size() - 1 - i];
            if (e.name == name && e.value == value) {
                enc_int(kStatic.size() + 1 + i, 7, 0x80, block);
                return;
            }
        }
        // 3) name-only match -> literal with incremental indexing (0x40)
        for (size_t i = 0; i < kStatic.size(); ++i) {
            if (name == kStatic[i].name) {
                enc_int(i + 1, 6, 0x40, block);
                enc_string(value, block);
                add_entry(name, value);
                return;
            }
        }
        for (size_t i = 0; i < dynamic_.size(); ++i) {
            const DynEntry& e = dynamic_[dynamic_.size() - 1 - i];
            if (e.name == name) {
                enc_int(kStatic.size() + 1 + i, 6, 0x40, block);
                enc_string(value, block);
                add_entry(name, value);
                return;
            }
        }
        // 4) unknown name -> literal with incremental indexing, index 0
        enc_int(0, 6, 0x40, block);
        enc_string(name, block);
        enc_string(value, block);
        add_entry(name, value);
    }
};

// ---------------------------------------------------------------------------
// Frame constants and small serialization helpers.
// ---------------------------------------------------------------------------
constexpr uint32_t kDefaultMaxFrame = 16384;
constexpr uint32_t kDefaultWindow   = 65535;
constexpr uint32_t kMax31           = 0x7FFFFFFFU;

constexpr uint8_t FR_DATA          = 0x0;
constexpr uint8_t FR_HEADERS       = 0x1;
constexpr uint8_t FR_PRIORITY      = 0x2;
constexpr uint8_t FR_RST_STREAM    = 0x3;
constexpr uint8_t FR_SETTINGS      = 0x4;
constexpr uint8_t FR_PING          = 0x6;
constexpr uint8_t FR_GOAWAY        = 0x7;
constexpr uint8_t FR_WINDOW_UPDATE = 0x8;
constexpr uint8_t FR_CONTINUATION  = 0x9;

constexpr uint8_t FLAG_ACK         = 0x1;
constexpr uint8_t FLAG_END_STREAM  = 0x1;
constexpr uint8_t FLAG_END_HEADERS = 0x4;
constexpr uint8_t FLAG_PADDED      = 0x8;
constexpr uint8_t FLAG_PRIORITY    = 0x20;

void put24(std::string& out, uint32_t v) {
    out.push_back(static_cast<char>((v >> 16) & 0xFF));
    out.push_back(static_cast<char>((v >> 8) & 0xFF));
    out.push_back(static_cast<char>(v & 0xFF));
}

void put32(std::string& out, uint32_t v) {
    for (int i = 3; i >= 0; --i)
        out.push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
}

void write_frame(std::string& out, uint8_t type, uint8_t flags,
                 uint32_t stream_id, const uint8_t* payload, size_t len) {
    put24(out, static_cast<uint32_t>(len));
    out.push_back(static_cast<char>(type));
    out.push_back(static_cast<char>(flags));
    put32(out, stream_id & kMax31);
    if (len) out.append(reinterpret_cast<const char*>(payload), len);
}

void write_frame_str(std::string& out, uint8_t type, uint8_t flags,
                     uint32_t stream_id, const std::string& payload) {
    write_frame(out, type, flags, stream_id,
                reinterpret_cast<const uint8_t*>(payload.data()),
                payload.size());
}

bool parse_u64(const std::string& s, uint64_t& v) {
    if (s.empty()) return false;
    uint64_t x = 0;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
        const uint64_t d = static_cast<uint64_t>(c - '0');
        if (x > (std::numeric_limits<uint64_t>::max() - d) / 10)
            return false;
        x = x * 10 + d;
    }
    v = x;
    return true;
}

std::vector<std::string> split_delim(const std::string& line, char delim) {
    std::vector<std::string> out;
    size_t start = 0;
    while (start <= line.size()) {
        size_t p = line.find(delim, start);
        if (p == std::string::npos) p = line.size();
        out.push_back(line.substr(start, p - start));
        if (p == line.size()) break;
        start = p + 1;
    }
    return out;
}

struct EncState {
    HpackEncoder hpack;
    uint32_t max_frame_size = kDefaultMaxFrame;
    uint64_t frame_count = 0;
    EncState() : hpack(4096) {}
};

Err emit_settings(EncState& st, uint16_t id, uint32_t val,
                  std::string& out) {
    uint8_t payload[6];
    payload[0] = static_cast<uint8_t>((id >> 8) & 0xFF);
    payload[1] = static_cast<uint8_t>(id & 0xFF);
    payload[2] = static_cast<uint8_t>((val >> 24) & 0xFF);
    payload[3] = static_cast<uint8_t>((val >> 16) & 0xFF);
    payload[4] = static_cast<uint8_t>((val >> 8) & 0xFF);
    payload[5] = static_cast<uint8_t>(val & 0xFF);
    write_frame(out, FR_SETTINGS, 0, 0, payload, 6);
    ++st.frame_count;
    if (id == 1) st.hpack.set_max_capacity(val);
    if (id == 5) {
        if (val < 16384 || val > 16777215) return Err::FRAME_SIZE;
        st.max_frame_size = val;
    }
    if (id == 4 && val > kMax31) return Err::FLOW_CONTROL;
    return Err::OK;
}

Err emit_headers(EncState& st, uint32_t sid, bool end_stream,
                 uint32_t max_frag, const std::string& hdr_spec,
                 std::string& out) {
    if (sid == 0 || (sid & 0x80000000U)) return Err::PROTOCOL;
    std::vector<std::pair<std::string, std::string>> headers;
    for (const auto& kv : split_delim(hdr_spec, ';')) {
        if (kv.empty()) continue;
        const size_t eq = kv.find('=');
        if (eq == std::string::npos) return Err::INVALID;
        headers.emplace_back(kv.substr(0, eq), kv.substr(eq + 1));
    }
    const std::string block = st.hpack.encode_block(headers);

    const uint8_t base_flags =
        FLAG_END_HEADERS | (end_stream ? FLAG_END_STREAM : 0);

    if (max_frag == 0 || block.size() <= max_frag) {
        write_frame_str(out, FR_HEADERS, base_flags, sid, block);
        ++st.frame_count;
        return Err::OK;
    }
    // Fragment across HEADERS + CONTINUATION frames.
    write_frame_str(out, FR_HEADERS,
                    end_stream ? FLAG_END_STREAM : static_cast<uint8_t>(0),
                    sid, block.substr(0, max_frag));
    ++st.frame_count;
    size_t off = max_frag;
    while (off < block.size()) {
        const size_t take = std::min<size_t>(max_frag, block.size() - off);
        const bool last = (off + take == block.size());
        write_frame_str(out, FR_CONTINUATION,
                        last ? FLAG_END_HEADERS : static_cast<uint8_t>(0),
                        sid, block.substr(off, take));
        ++st.frame_count;
        off += take;
    }
    return Err::OK;
}

Err emit_data(EncState& st, uint32_t sid, bool end_stream,
              uint32_t pad_len, const std::string& payload,
              std::string& out) {
    if (sid == 0) return Err::PROTOCOL;
    uint8_t flags = end_stream ? FLAG_END_STREAM : 0;
    if (pad_len > 0) {
        flags |= FLAG_PADDED;
        std::string body;
        body.push_back(static_cast<char>(pad_len & 0xFF));
        body += payload;
        body.append(pad_len, static_cast<char>(0));
        write_frame_str(out, FR_DATA, flags, sid, body);
    } else {
        write_frame_str(out, FR_DATA, flags, sid, payload);
    }
    ++st.frame_count;
    return Err::OK;
}

int cmd_encode(const std::string& script_path, const std::string& out_path) {
    std::ifstream in(script_path);
    if (!in) return fail_err("INVALID");
    std::string out;
    static const char kPreface[24] = {
        'P','R','I',' ','*',' ','H','T','T','P','/','2','.','0',
        '\r','\n','\r','\n','S','M','\r','\n','\r','\n'};
    out.append(kPreface, 24);

    EncState st;
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        const size_t first = line.find_first_not_of(" \t");
        if (first == std::string::npos || line[first] == '#') continue;
        std::istringstream ss(line);
        std::string op;
        ss >> op;
        Err e = Err::OK;
        if (op == "SETTINGS") {
            std::string a, b;
            ss >> a >> b;
            uint64_t id, val;
            if (!parse_u64(a, id) || !parse_u64(b, val) || id > 65535 ||
                val > std::numeric_limits<uint32_t>::max())
                return fail_err("INVALID");
            e = emit_settings(st, static_cast<uint16_t>(id),
                              static_cast<uint32_t>(val), out);
        } else if (op == "HEADERS") {
            std::string sid_s, es_s, frag_s, spec;
            ss >> sid_s >> es_s >> frag_s;
            std::getline(ss, spec);
            const size_t p = spec.find_first_not_of(" \t");
            if (p != std::string::npos) spec = spec.substr(p);
            else spec.clear();
            uint64_t sid, es, frag;
            if (!parse_u64(sid_s, sid) || !parse_u64(es_s, es) ||
                !parse_u64(frag_s, frag) || sid > kMax31 || es > 1)
                return fail_err("INVALID");
            e = emit_headers(st, static_cast<uint32_t>(sid), es == 1,
                             static_cast<uint32_t>(frag), spec, out);
        } else if (op == "DATA") {
            std::string sid_s, es_s, pad_s, payload;
            ss >> sid_s >> es_s >> pad_s;
            std::getline(ss, payload);
            const size_t p = payload.find_first_not_of(" \t");
            if (p != std::string::npos) payload = payload.substr(p);
            else payload.clear();
            uint64_t sid, es, pad;
            if (!parse_u64(sid_s, sid) || !parse_u64(es_s, es) ||
                !parse_u64(pad_s, pad) || sid > kMax31 || es > 1 ||
                pad > 255)
                return fail_err("INVALID");
            e = emit_data(st, static_cast<uint32_t>(sid), es == 1,
                          static_cast<uint32_t>(pad), payload, out);
        } else if (op == "WINDOW_UPDATE") {
            std::string a, b;
            ss >> a >> b;
            uint64_t sid, inc;
            if (!parse_u64(a, sid) || !parse_u64(b, inc) || sid > kMax31)
                return fail_err("INVALID");
            if (inc == 0) return fail_err("PROTOCOL_ERROR");
            if (inc > kMax31) return fail_err("FLOW_CONTROL_ERROR");
            std::string payload;
            put32(payload, static_cast<uint32_t>(inc));
            write_frame_str(out, FR_WINDOW_UPDATE, 0,
                            static_cast<uint32_t>(sid), payload);
            ++st.frame_count;
        } else if (op == "RST_STREAM") {
            std::string a, b;
            ss >> a >> b;
            uint64_t sid, code;
            if (!parse_u64(a, sid) || !parse_u64(b, code) ||
                sid > kMax31 || sid == 0 ||
                code > std::numeric_limits<uint32_t>::max())
                return fail_err("INVALID");
            std::string payload;
            put32(payload, static_cast<uint32_t>(code));
            write_frame_str(out, FR_RST_STREAM, 0,
                            static_cast<uint32_t>(sid), payload);
            ++st.frame_count;
        } else if (op == "PING") {
            std::string ack_s, opaque;
            ss >> ack_s >> opaque;
            uint64_t ack;
            if (!parse_u64(ack_s, ack) || ack > 1 || opaque.size() != 8)
                return fail_err("INVALID");
            write_frame(out, FR_PING, ack ? FLAG_ACK : 0, 0,
                        reinterpret_cast<const uint8_t*>(opaque.data()), 8);
            ++st.frame_count;
        } else if (op == "GOAWAY") {
            std::string a, b;
            ss >> a >> b;
            uint64_t last, code;
            if (!parse_u64(a, last) || !parse_u64(b, code) ||
                last > kMax31 ||
                code > std::numeric_limits<uint32_t>::max())
                return fail_err("INVALID");
            std::string payload;
            put32(payload, static_cast<uint32_t>(last));
            put32(payload, static_cast<uint32_t>(code));
            write_frame_str(out, FR_GOAWAY, 0, 0, payload);
            ++st.frame_count;
        } else {
            return fail_err("INVALID");
        }
        if (e != Err::OK) return fail_err(err_name(e));
    }

    std::ofstream of(out_path, std::ios::binary | std::ios::trunc);
    if (!of) return fail_err("INVALID");
    of.write(out.data(), static_cast<std::streamsize>(out.size()));
    if (!of) return fail_err("INVALID");
    std::cout << "{\"op\":\"encode\",\"frames\":" << st.frame_count
              << ",\"bytes\":" << out.size() << "}\n";
    return 0;
}

// ---------------------------------------------------------------------------
// HPACK decoder with synchronized FIFO dynamic table.
// ---------------------------------------------------------------------------
class HpackDecoder {
public:
    // Decode one complete header block. name/value pairs are appended to
    // out; every successfully decoded header increments *count by one.
    Err decode(const uint8_t* data, size_t len,
               std::vector<std::pair<std::string, std::string>>& out,
               uint64_t& count) {
        size_t pos = 0;
        bool size_update_allowed = true;
        while (pos < len) {
            const uint8_t first = data[pos];
            if (first & 0x80U) {
                // Section 6.1: indexed header field.
                uint64_t idx;
                Err e = dec_int(data, len, pos, 7, idx);
                if (e != Err::OK) return e;
                if (idx == 0) return Err::COMPRESSION;
                std::string name, value;
                e = lookup(idx, name, value);
                if (e != Err::OK) return e;
                out.emplace_back(std::move(name), std::move(value));
                ++count;
                size_update_allowed = false;
            } else if (first & 0x40U) {
                // Section 6.2.1: literal with incremental indexing.
                std::string name, value;
                Err e = read_literal(data, len, pos, name, value, true);
                if (e != Err::OK) return e;
                out.emplace_back(std::move(name), std::move(value));
                ++count;
                size_update_allowed = false;
            } else if (first & 0x20U) {
                // Section 6.3: dynamic table size update.
                if (!size_update_allowed) return Err::COMPRESSION;
                uint64_t new_size;
                Err e = dec_int(data, len, pos, 5, new_size);
                if (e != Err::OK) return e;
                // RFC 7541 section 4.2: a size update is bounded by the
                // SETTINGS_HEADER_TABLE_SIZE ceiling, not the table's
                // current (possibly reduced) capacity.
                if (new_size > capacity_limit_) return Err::COMPRESSION;
                max_capacity_ = static_cast<size_t>(new_size);
                evict_fit();
            } else if (first & 0x10U) {
                // 0001xxxx is never a legal representation.
                return Err::COMPRESSION;
            } else {
                // Section 6.2.2: literal without indexing (0000 prefix).
                std::string name, value;
                Err e = read_literal(data, len, pos, name, value, false);
                if (e != Err::OK) return e;
                out.emplace_back(std::move(name), std::move(value));
                ++count;
                size_update_allowed = false;
            }
        }
        return Err::OK;
    }

    void set_capacity_limit(size_t cap) {
        capacity_limit_ = cap;
        if (max_capacity_ > cap) {
            max_capacity_ = cap;
            evict_fit();
        }
    }

    size_t table_size() const { return cur_size_; }

private:
    // front() = oldest; back() = newest (dynamic index 62 maps to back()).
    std::vector<DynEntry> dynamic_;
    size_t max_capacity_ = 4096;
    size_t capacity_limit_ = 4096;
    size_t cur_size_ = 0;

    Err lookup(uint64_t idx, std::string& name, std::string& value) const {
        if (idx == 0) return Err::COMPRESSION;
        if (idx <= kStatic.size()) {
            const HpName& s = kStatic[static_cast<size_t>(idx - 1)];
            name = s.name;
            value = s.value;
            return Err::OK;
        }
        const uint64_t d = idx - (kStatic.size() + 1);
        if (d >= dynamic_.size()) return Err::COMPRESSION;  // out of range
        const DynEntry& e =
            dynamic_[dynamic_.size() - 1 - static_cast<size_t>(d)];
        name = e.name;
        value = e.value;
        return Err::OK;
    }

    void evict_fit() {
        while (cur_size_ > max_capacity_ && !dynamic_.empty()) {
            cur_size_ -= dynamic_.front().cost();
            dynamic_.erase(dynamic_.begin());
        }
    }

    void add_entry(std::string name, std::string value) {
        DynEntry e{std::move(name), std::move(value)};
        const size_t cost = e.cost();
        if (cost > max_capacity_) {
            dynamic_.clear();
            cur_size_ = 0;
            return;
        }
        while (!dynamic_.empty() && cur_size_ + cost > max_capacity_) {
            cur_size_ -= dynamic_.front().cost();
            dynamic_.erase(dynamic_.begin());
        }
        cur_size_ += cost;
        dynamic_.push_back(std::move(e));
    }

    Err read_literal(const uint8_t* data, size_t len, size_t& pos,
                     std::string& name, std::string& value, bool indexed) {
        uint64_t idx;
        Err e = dec_int(data, len, pos, 6, idx);
        if (e != Err::OK) return e;
        if (idx != 0) {
            std::string ignored;
            e = lookup(idx, name, ignored);
            if (e != Err::OK) return e;
        } else {
            std::string_view sv;
            e = dec_string(data, len, pos, sv);
            if (e != Err::OK) return e;
            name.assign(sv.data(), sv.size());
        }
        std::string_view val_sv;
        e = dec_string(data, len, pos, val_sv);
        if (e != Err::OK) return e;
        value.assign(val_sv.data(), val_sv.size());
        if (indexed) add_entry(name, value);
        return Err::OK;
    }
};

// ---------------------------------------------------------------------------
// Stream bookkeeping for the parsing state machine.
// ---------------------------------------------------------------------------
enum class StreamState {
    IDLE,
    OPEN,
    HALF_CLOSED_REMOTE,
    CLOSED,
};

struct StreamCtx {
    StreamState state = StreamState::IDLE;
    int64_t window = static_cast<int64_t>(kDefaultWindow);
};

struct ParseResult {
    uint64_t frames = 0;
    uint64_t streams = 0;
    uint64_t headers_decoded = 0;
    uint64_t data_bytes = 0;
    size_t dyn_table_size = 0;
    int64_t conn_window = static_cast<int64_t>(kDefaultWindow);
    uint64_t stream_hash = 0xcbf29ce484222325ULL;  // FNV-1a 64 offset
};

// ---------------------------------------------------------------------------
// Incremental HTTP/2 frame parser: arbitrary byte boundaries must produce
// exactly the same result as a whole-buffer parse.
// ---------------------------------------------------------------------------
class FrameParser {
public:
    Err feed(const uint8_t* data, size_t len) {
        for (size_t i = 0; i < len; ++i) {
            Err e = feed_byte(data[i]);
            if (e != Err::OK) return e;
        }
        return Err::OK;
    }

    Err finish() const {
        // A header block left open (truncated stream), a half-read frame
        // header, or an uncollected payload all indicate a truncated
        // connection and are protocol errors.
        if (phase_ == P_PAYLOAD || hdr_pos_ != 0 || hdr_block_open_)
            return Err::PROTOCOL;
        return Err::OK;
    }

    const ParseResult& result() const { return res_; }

private:
    enum Phase {
        P_PREFACE,    // matching the 24-byte connection preface
        P_HEADER,     // collecting the 9-byte frame header
        P_PAYLOAD,    // collecting the frame payload
    };

    Phase phase_ = P_PREFACE;
    size_t preface_pos_ = 0;
    size_t hdr_pos_ = 0;
    uint8_t hdr_buf_[9];
    std::string accum_;
    size_t consumed_ = 0;

    uint32_t frame_len_ = 0;
    uint8_t frame_type_ = 0;
    uint8_t frame_flags_ = 0;
    uint32_t frame_stream_ = 0;

    // CONTINUATION continuity.
    bool hdr_block_open_ = false;
    uint32_t hdr_block_stream_ = 0;
    std::string hdr_block_;

    // Negotiated limits / flow control.
    uint32_t max_frame_size_ = kDefaultMaxFrame;
    int64_t conn_window_ = static_cast<int64_t>(kDefaultWindow);
    uint32_t last_stream_ = 0;

    HpackDecoder hpack_;
    std::unordered_map<uint32_t, StreamCtx> streams_;
    ParseResult res_;

    static const char* preface() {
        return "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n";
    }

    static void fnv_byte(ParseResult& r, uint8_t b) {
        r.stream_hash ^= b;
        r.stream_hash *= 0x100000001b3ULL;
    }

    static void fnv_u32(ParseResult& r, uint32_t v) {
        for (int i = 0; i < 4; ++i)
            fnv_byte(r, static_cast<uint8_t>((v >> (8 * i)) & 0xFF));
    }

    void compact() {
        if (consumed_ == 0) return;
        accum_.erase(0, consumed_);
        consumed_ = 0;
    }

    Err feed_byte(uint8_t b) {
        switch (phase_) {
            case P_PREFACE: {
                if (static_cast<uint8_t>(preface()[preface_pos_]) != b)
                    return Err::PROTOCOL;
                if (++preface_pos_ == 24) phase_ = P_HEADER;
                return Err::OK;
            }
            case P_HEADER:
                hdr_buf_[hdr_pos_++] = b;
                if (hdr_pos_ == 9) {
                    frame_len_ = (uint32_t(hdr_buf_[0]) << 16) |
                                 (uint32_t(hdr_buf_[1]) << 8) |
                                 uint32_t(hdr_buf_[2]);
                    frame_type_ = hdr_buf_[3];
                    frame_flags_ = hdr_buf_[4];
                    frame_stream_ = (uint32_t(hdr_buf_[5]) << 24) |
                                    (uint32_t(hdr_buf_[6]) << 16) |
                                    (uint32_t(hdr_buf_[7]) << 8) |
                                    uint32_t(hdr_buf_[8]);
                    frame_stream_ &= kMax31;
                    hdr_pos_ = 0;
                    if (frame_len_ > max_frame_size_)
                        return Err::FRAME_SIZE;
                    if (frame_len_ == 0) {
                        Err e = dispatch_empty();
                        if (e != Err::OK) return e;
                    } else {
                        accum_.clear();
                        consumed_ = 0;
                        phase_ = P_PAYLOAD;
                    }
                }
                return Err::OK;
            case P_PAYLOAD:
                accum_.push_back(static_cast<char>(b));
                if (accum_.size() - consumed_ == frame_len_) {
                    Err e = dispatch_payload(
                        reinterpret_cast<const uint8_t*>(
                            accum_.data() + consumed_),
                        frame_len_);
                    if (e != Err::OK) return e;
                    consumed_ = accum_.size();
                    compact();
                    phase_ = P_HEADER;
                }
                return Err::OK;
        }
        return Err::PROTOCOL;
    }

    StreamCtx& get_stream(uint32_t sid) {
        auto it = streams_.find(sid);
        if (it == streams_.end()) {
            auto p = streams_.emplace(sid, StreamCtx{});
            return p.first->second;
        }
        return it->second;
    }

    Err dispatch_empty() {
        // Frames whose payload length is zero.
        if (hdr_block_open_) {
            if (frame_type_ != FR_CONTINUATION) return Err::PROTOCOL;
            if (frame_stream_ != hdr_block_stream_) return Err::PROTOCOL;
            if (frame_flags_ & FLAG_END_HEADERS)
                return finish_header_block();
            ++res_.frames;
            return Err::OK;  // empty CONTINUATION keeps block open
        }
        switch (frame_type_) {
            case FR_DATA:
                return handle_data(nullptr, 0);  // zero-length DATA is legal
            case FR_HEADERS:
                return dispatch_headers(nullptr, 0);
            case FR_CONTINUATION:
                return Err::PROTOCOL;  // no open block
            case FR_SETTINGS:
                if (frame_stream_ != 0) return Err::PROTOCOL;
                if (frame_flags_ & FLAG_ACK) {
                    ++res_.frames;
                    return Err::OK;
                }
                return Err::FRAME_SIZE;  // empty non-ACK SETTINGS illegal
            case FR_PING:
                if (frame_stream_ != 0) return Err::PROTOCOL;
                return Err::FRAME_SIZE;
            case FR_WINDOW_UPDATE:
                return Err::FRAME_SIZE;
            case FR_RST_STREAM:
                return Err::FRAME_SIZE;
            case FR_GOAWAY:
                if (frame_stream_ != 0) return Err::PROTOCOL;
                return Err::FRAME_SIZE;
            case FR_PRIORITY:
                if (frame_stream_ == 0) return Err::PROTOCOL;
                return Err::FRAME_SIZE;
            default:
                ++res_.frames;
                return Err::OK;  // unknown types are ignored
        }
    }

    Err dispatch_payload(const uint8_t* p, uint32_t len) {
        if (hdr_block_open_) {
            // While a header block is open only matching CONTINUATION
            // frames may appear.
            if (frame_type_ != FR_CONTINUATION) return Err::PROTOCOL;
            if (frame_stream_ != hdr_block_stream_) return Err::PROTOCOL;
            hdr_block_.append(reinterpret_cast<const char*>(p), len);
            if (frame_flags_ & FLAG_END_HEADERS)
                return finish_header_block();
            ++res_.frames;
            return Err::OK;
        }
        switch (frame_type_) {
            case FR_DATA:          return handle_data(p, len);
            case FR_HEADERS:       return dispatch_headers(p, len);
            case FR_PRIORITY:      return handle_priority(p, len);
            case FR_RST_STREAM:    return handle_rst(len);
            case FR_SETTINGS:      return handle_settings(p, len);
            case FR_PING:          return handle_ping(p, len);
            case FR_GOAWAY:        return handle_goaway(p, len);
            case FR_WINDOW_UPDATE: return handle_window_update(p, len);
            case FR_CONTINUATION:  return Err::PROTOCOL;
            default:
                ++res_.frames;  // unknown frame types are ignored
                return Err::OK;
        }
    }

    Err dispatch_headers(const uint8_t* p, uint32_t len) {
        if (frame_stream_ == 0) return Err::PROTOCOL;
        // Client stream ids are odd and strictly increasing.
        if ((frame_stream_ & 1U) == 0 || frame_stream_ <= last_stream_)
            return Err::PROTOCOL;

        uint32_t off = 0;
        if (frame_flags_ & FLAG_PADDED) {
            if (len < 1) return Err::PROTOCOL;
            const uint32_t pad = p[0];
            off = 1;
            if (pad > len - off) return Err::PROTOCOL;
            len -= pad;
        }
        if (frame_flags_ & FLAG_PRIORITY) {
            if (len - off < 5) return Err::PROTOCOL;
            off += 5;  // stream dependency (4) + weight (1)
        }
        if (off > len) return Err::PROTOCOL;
        const uint8_t* block = p + off;
        const uint32_t block_len = len - off;

        // A HEADERS frame may only open a brand-new client stream. Any reuse
        // of a known stream id (open, half-closed or closed) is illegal.
        auto known = streams_.find(frame_stream_);
        if (known != streams_.end()) {
            if (known->second.state == StreamState::CLOSED ||
                known->second.state ==
                    StreamState::HALF_CLOSED_REMOTE)
                return Err::STREAM_CLOSED;
            return Err::PROTOCOL;  // second HEADERS on an open stream
        }
        StreamCtx& sc = get_stream(frame_stream_);
        sc.state = StreamState::OPEN;
        last_stream_ = frame_stream_;
        ++res_.streams;
        fnv_u32(res_, frame_stream_);

        if ((frame_flags_ & FLAG_END_HEADERS) == 0) {
            hdr_block_open_ = true;
            hdr_block_stream_ = frame_stream_;
            hdr_block_.clear();
            hdr_block_.append(reinterpret_cast<const char*>(block),
                              block_len);
            ++res_.frames;
            return Err::OK;
        }
        Err e = decode_block(block, block_len);
        if (e != Err::OK) return e;
        if (frame_flags_ & FLAG_END_STREAM)
            sc.state = StreamState::HALF_CLOSED_REMOTE;
        ++res_.frames;
        return Err::OK;
    }

    Err finish_header_block() {
        Err e = decode_block(
            reinterpret_cast<const uint8_t*>(hdr_block_.data()),
            hdr_block_.size());
        hdr_block_.clear();
        hdr_block_open_ = false;
        if (e != Err::OK) return e;
        StreamCtx& sc = get_stream(hdr_block_stream_);
        if (frame_flags_ & FLAG_END_STREAM)
            sc.state = StreamState::HALF_CLOSED_REMOTE;
        ++res_.frames;
        return Err::OK;
    }

    Err decode_block(const uint8_t* p, size_t len) {
        std::vector<std::pair<std::string, std::string>> headers;
        const uint64_t before = res_.headers_decoded;
        Err e = hpack_.decode(p, len, headers, res_.headers_decoded);
        if (e != Err::OK) return e;
        // Fold every decoded pair into the deterministic stream hash.
        for (uint64_t i = before; i < res_.headers_decoded; ++i) {
            const auto& kv = headers[static_cast<size_t>(i - before)];
            for (char c : kv.first)
                fnv_byte(res_, static_cast<uint8_t>(c));
            fnv_byte(res_, 0);
            for (char c : kv.second)
                fnv_byte(res_, static_cast<uint8_t>(c));
            fnv_byte(res_, 0);
        }
        res_.dyn_table_size = hpack_.table_size();
        return Err::OK;
    }

    Err handle_data(const uint8_t* p, uint32_t len) {
        if (frame_stream_ == 0) return Err::PROTOCOL;
        uint32_t off = 0;
        uint32_t pad = 0;
        if (frame_flags_ & FLAG_PADDED) {
            if (len < 1 || p == nullptr) return Err::PROTOCOL;
            pad = p[0];
            off = 1;
            if (pad > len - off) return Err::PROTOCOL;
        }
        const uint32_t app_len = len - off - pad;

        auto it = streams_.find(frame_stream_);
        if (it == streams_.end()) return Err::PROTOCOL;
        StreamCtx& sc = it->second;
        if (sc.state == StreamState::HALF_CLOSED_REMOTE ||
            sc.state == StreamState::CLOSED) {
            return Err::STREAM_CLOSED;
        }

        // Flow control: the whole frame payload (padding included) consumes
        // connection and stream window credit; neither may go negative.
        const int64_t cost = static_cast<int64_t>(len);
        if (cost > conn_window_) return Err::FLOW_CONTROL;
        if (cost > sc.window) return Err::FLOW_CONTROL;
        conn_window_ -= cost;
        sc.window -= cost;

        res_.data_bytes += app_len;
        for (uint32_t i = 0; i < app_len; ++i)
            fnv_byte(res_, p[off + i]);
        if (frame_flags_ & FLAG_END_STREAM)
            sc.state = StreamState::HALF_CLOSED_REMOTE;
        ++res_.frames;
        res_.conn_window = conn_window_;
        return Err::OK;
    }

    Err handle_priority(const uint8_t* p, uint32_t len) {
        if (frame_stream_ == 0) return Err::PROTOCOL;
        if (len != 5) return Err::FRAME_SIZE;
        // Reserved bit and self-dependency are validated loosely: the five
        // payload bytes themselves are consumed as dependency + weight.
        const uint32_t dep = (uint32_t(p[0]) << 24) |
                             (uint32_t(p[1]) << 16) |
                             (uint32_t(p[2]) << 8) | uint32_t(p[3]);
        if ((dep & kMax31) == frame_stream_) return Err::PROTOCOL;
        ++res_.frames;
        return Err::OK;
    }

    Err handle_rst(uint32_t len) {
        if (frame_stream_ == 0) return Err::PROTOCOL;
        if (len != 4) return Err::FRAME_SIZE;
        auto it = streams_.find(frame_stream_);
        // RFC 7540 section 5.1: RST_STREAM on an idle (never opened) stream
        // is a connection error of type PROTOCOL_ERROR.
        if (it == streams_.end()) return Err::PROTOCOL;
        it->second.state = StreamState::CLOSED;
        ++res_.frames;
        return Err::OK;
    }

    Err handle_settings(const uint8_t* p, uint32_t len) {
        if (frame_stream_ != 0) return Err::PROTOCOL;
        if (frame_flags_ & FLAG_ACK) {
            if (len != 0) return Err::FRAME_SIZE;
            ++res_.frames;
            return Err::OK;
        }
        if (len % 6 != 0) return Err::FRAME_SIZE;
        for (uint32_t i = 0; i < len; i += 6) {
            const uint16_t id = static_cast<uint16_t>(
                (uint16_t(p[i]) << 8) | p[i + 1]);
            const uint32_t val = (uint32_t(p[i + 2]) << 24) |
                                 (uint32_t(p[i + 3]) << 16) |
                                 (uint32_t(p[i + 4]) << 8) |
                                 uint32_t(p[i + 5]);
            switch (id) {
                case 1:  // SETTINGS_HEADER_TABLE_SIZE
                    hpack_.set_capacity_limit(val);
                    break;
                case 4:  // SETTINGS_INITIAL_WINDOW_SIZE
                    if (val > kMax31) return Err::FLOW_CONTROL;
                    break;
                case 5:  // SETTINGS_MAX_FRAME_SIZE
                    if (val < 16384 || val > 16777215)
                        return Err::FRAME_SIZE;
                    max_frame_size_ = val;
                    break;
                default:
                    break;  // unknown identifiers are ignored
            }
        }
        ++res_.frames;
        res_.dyn_table_size = hpack_.table_size();
        return Err::OK;
    }

    Err handle_ping(const uint8_t* p, uint32_t len) {
        if (frame_stream_ != 0) return Err::PROTOCOL;
        if (len != 8) return Err::FRAME_SIZE;
        for (uint32_t i = 0; i < 8; ++i) fnv_byte(res_, p[i]);
        ++res_.frames;
        return Err::OK;
    }

    Err handle_goaway(const uint8_t* p, uint32_t len) {
        if (frame_stream_ != 0) return Err::PROTOCOL;
        if (len < 8) return Err::FRAME_SIZE;
        const uint32_t last = (uint32_t(p[0]) << 24) |
                              (uint32_t(p[1]) << 16) |
                              (uint32_t(p[2]) << 8) | uint32_t(p[3]);
        if (last & 0x80000000U) return Err::PROTOCOL;
        ++res_.frames;
        return Err::OK;
    }

    Err handle_window_update(const uint8_t* p, uint32_t len) {
        if (len != 4) return Err::FRAME_SIZE;
        const uint32_t raw = (uint32_t(p[0]) << 24) |
                             (uint32_t(p[1]) << 16) |
                             (uint32_t(p[2]) << 8) | uint32_t(p[3]);
        // RFC 7540 section 6.9: the top R bit is reserved and ignored; the
        // 31-bit increment is zero -> PROTOCOL_ERROR, and any increment that
        // would overflow the running window -> FLOW_CONTROL_ERROR.
        const uint32_t inc = raw & kMax31;
        if (inc == 0) return Err::PROTOCOL;
        if (frame_stream_ == 0) {
            if (inc > static_cast<uint32_t>(
                    std::numeric_limits<int64_t>::max() - conn_window_))
                return Err::FLOW_CONTROL;
            conn_window_ += static_cast<int64_t>(inc);
            res_.conn_window = conn_window_;
        } else {
            auto it = streams_.find(frame_stream_);
            if (it == streams_.end()) return Err::PROTOCOL;
            StreamCtx& sc = it->second;
            if (sc.state == StreamState::CLOSED)
                return Err::STREAM_CLOSED;
            if (inc > static_cast<uint32_t>(
                    std::numeric_limits<int64_t>::max() - sc.window))
                return Err::FLOW_CONTROL;
            sc.window += static_cast<int64_t>(inc);
        }
        ++res_.frames;
        return Err::OK;
    }
};

// ---------------------------------------------------------------------------
// Chunk-spec parsing: "full", one positive size, or a cyclic size list.
// ---------------------------------------------------------------------------
bool parse_chunk_spec(const std::string& spec, bool& full,
                      std::vector<size_t>& sizes) {
    full = false;
    sizes.clear();
    if (spec == "full") {
        full = true;
        return true;
    }
    for (const auto& tok : split_delim(spec, ',')) {
        if (tok.empty()) return false;
        uint64_t v;
        if (!parse_u64(tok, v) || v == 0 ||
            v > std::numeric_limits<size_t>::max())
            return false;
        sizes.push_back(static_cast<size_t>(v));
    }
    return !sizes.empty();
}

int cmd_parse(const std::string& bin_path, const std::string& chunk_spec) {
    bool full;
    std::vector<size_t> sizes;
    if (!parse_chunk_spec(chunk_spec, full, sizes)) return 2;

    std::ifstream in(bin_path, std::ios::binary);
    if (!in) return fail_err("INVALID");
    std::string buf;
    {
        std::ostringstream ss;
        ss << in.rdbuf();
        buf = ss.str();
    }

    FrameParser parser;
    const uint8_t* data = reinterpret_cast<const uint8_t*>(buf.data());
    size_t pos = 0;
    size_t cycle = 0;
    Err e = Err::OK;
    while (pos < buf.size()) {
        size_t take;
        if (full) take = buf.size() - pos;
        else {
            take = std::min(sizes[cycle % sizes.size()],
                            buf.size() - pos);
            ++cycle;
        }
        e = parser.feed(data + pos, take);
        if (e != Err::OK) return fail_err(err_name(e));
        pos += take;
    }
    e = parser.finish();
    if (e != Err::OK) return fail_err(err_name(e));

    const ParseResult& r = parser.result();
    char hash[17];
    std::snprintf(hash, sizeof(hash), "%016llx",
                  static_cast<unsigned long long>(r.stream_hash));
    std::cout << "{\"op\":\"parse\",\"ok\":true,\"frames\":" << r.frames
              << ",\"streams\":" << r.streams
              << ",\"headers_decoded\":" << r.headers_decoded
              << ",\"data_bytes\":" << r.data_bytes
              << ",\"dyn_table_size\":" << r.dyn_table_size
              << ",\"conn_window\":" << r.conn_window
              << ",\"stream_hash\":\"" << hash << "\"}\n";
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark: build 100,000 multiplexed frames in memory and parse them with
// three different chunk granularities.
// ---------------------------------------------------------------------------
#if defined(__APPLE__) && defined(__MACH__)
size_t peak_rss_bytes() {
    task_basic_info info;
    mach_msg_type_number_t count = TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), TASK_BASIC_INFO,
                  reinterpret_cast<task_info_t>(&info), &count) != KERN_SUCCESS)
        return 0;
    return info.resident_size;
}
#else
size_t peak_rss_bytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
    return static_cast<size_t>(ru.ru_maxrss) * 1024;
}
#endif

int cmd_bench() {
    constexpr uint64_t kTargetFrames = 100000;
    constexpr size_t kMiB = 1024 * 1024;

    const auto t0 = std::chrono::steady_clock::now();

    // --- Encode the multiplexed stream in memory. -------------------------
    std::string wire;
    static const char kPreface[24] = {
        'P','R','I',' ','*',' ','H','T','T','P','/','2','.','0',
        '\r','\n','\r','\n','S','M','\r','\n','\r','\n'};
    wire.append(kPreface, 24);

    EncState st;
    // Two header-table settings: exercises dynamic table size updates and
    // FIFO eviction while the stream runs.
    emit_settings(st, 1, 4096, wire);
    emit_settings(st, 4, 65535, wire);
    emit_settings(st, 5, 16384, wire);
    emit_settings(st, 1, 2048, wire);

    uint32_t sid = 1;
    uint32_t req = 0;
    while (st.frame_count < kTargetFrames) {
        // Reserve room: per request we emit a HEADERS (+1 CONTINUATION
        // when fragmented), two WINDOW_UPDATE frames and a DATA frame.
        // Stop before we would overshoot, and fill the rest with PINGs.
        const uint64_t budget = kTargetFrames - st.frame_count;
        if (budget < 5) break;

        const bool compressed = (req % 5 == 0);  // ~20% dynamic-table use
        std::ostringstream hb;
        hb << ":method=" << (req % 3 == 0 ? "POST" : "GET")
           << "; :scheme=https;:path=/api/v" << (req % 4)
           << "/resource/" << req
           << ";x-trace=trace-" << req
           << ";x-tenant=tenant-" << (req % 17);
        if (compressed)
            hb << ";x-dyn=dynamic-payload-" << (req % 251);
        const std::string spec = hb.str();

        // Open the stream first so the flow-control frames target a live
        // stream; every 7th request forces CONTINUATION fragmentation.
        const uint32_t frag = (req % 7 == 0) ? 24u : 0u;
        Err e = emit_headers(st, sid, false, frag, spec, wire);
        if (e != Err::OK) return fail_err(err_name(e));

        // Refill flow-control credit before the DATA frame.
        std::string wu;
        put32(wu, 8192);
        write_frame_str(wire, FR_WINDOW_UPDATE, 0, 0, wu);
        write_frame_str(wire, FR_WINDOW_UPDATE, 0, sid, wu);
        st.frame_count += 2;

        std::string payload = "body-";
        payload += std::to_string(req);
        e = emit_data(st, sid, true, 0, payload, wire);
        if (e != Err::OK) return fail_err(err_name(e));

        sid += 2;
        ++req;
    }
    // Top up with fixed-size PING frames until the exact frame target.
    while (st.frame_count < kTargetFrames) {
        static const uint8_t opaque[8] = {'p','i','n','g','p','n','g','!'};
        write_frame(wire, FR_PING, 0, 0, opaque, 8);
        ++st.frame_count;
    }

    const auto t1 = std::chrono::steady_clock::now();

    // --- Parse three times with different granularities. ------------------
    struct Spec { const char* name; bool full; std::vector<size_t> sizes; };
    Spec specs[3] = {
        {"full", true, {}},
        {"13",   false, {13}},
        {"37",   false, {37}},
    };
    const uint8_t* data = reinterpret_cast<const uint8_t*>(wire.data());
    uint64_t hashes[3] = {0, 0, 0};
    uint64_t frame_counts[3] = {0, 0, 0};
    Err e = Err::OK;
    for (int s = 0; s < 3; ++s) {
        FrameParser parser;
        size_t pos = 0, cycle = 0;
        while (pos < wire.size()) {
            size_t take;
            if (specs[s].full) take = wire.size() - pos;
            else {
                take = std::min(specs[s].sizes[cycle % specs[s].sizes.size()],
                                wire.size() - pos);
                ++cycle;
            }
            e = parser.feed(data + pos, take);
            if (e != Err::OK) return fail_err(err_name(e));
            pos += take;
        }
        e = parser.finish();
        if (e != Err::OK) return fail_err(err_name(e));
        hashes[s] = parser.result().stream_hash;
        frame_counts[s] = parser.result().frames;
    }

    const auto t2 = std::chrono::steady_clock::now();
    const double seconds =
        std::chrono::duration<double>(t2 - t0).count();
    const double encode_seconds =
        std::chrono::duration<double>(t1 - t0).count();
    const size_t rss = peak_rss_bytes();

    const bool hash_match = hashes[0] == hashes[1] && hashes[1] == hashes[2];
    const bool frames_match =
        frame_counts[0] == kTargetFrames &&
        frame_counts[1] == kTargetFrames &&
        frame_counts[2] == kTargetFrames;
    const bool ok = hash_match && frames_match && seconds <= 0.55 &&
                    rss <= 48 * kMiB;

    char hbuf[17];
    std::snprintf(hbuf, sizeof(hbuf), "%016llx",
                  static_cast<unsigned long long>(hashes[0]));
    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"frames\":" << frame_counts[0]
              << ",\"requests\":" << req
              << ",\"seconds\":" << seconds
              << ",\"encode_seconds\":" << encode_seconds
              << ",\"rss_bytes\":" << rss
              << ",\"rss_mib\":" << (static_cast<double>(rss) / kMiB)
              << ",\"stream_hash\":\"" << hbuf << "\"}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    const std::string cmd = argv[1];
    if (cmd == "encode" && argc == 4) return cmd_encode(argv[2], argv[3]);
    if (cmd == "parse" && argc == 4) return cmd_parse(argv[2], argv[3]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
    return 2;
}
