#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace {

constexpr uint8_t kMagic[8] = {'R', 'N', 'S', 'C', '0', '1', 0, 0};
constexpr uint32_t kScaleBits = 12;
constexpr uint32_t kScale = 1U << kScaleBits;
constexpr uint32_t kScaleMask = kScale - 1U;
constexpr uint32_t kRansL = 1U << 23;

uint32_t g_crc_table[256];
bool g_crc_init = false;

void init_crc32() {
    if (g_crc_init) return;
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int b = 0; b < 8; ++b) c = (c & 1U) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
        g_crc_table[i] = c;
    }
    g_crc_init = true;
}

uint32_t crc32_update(uint32_t crc, const uint8_t* data, size_t len) {
    init_crc32();
    uint32_t c = ~crc;
    for (size_t i = 0; i < len; ++i) c = g_crc_table[(c ^ data[i]) & 0xFFU] ^ (c >> 8);
    return ~c;
}

std::string hex32(uint32_t v) {
    static const char* kH = "0123456789abcdef";
    std::string s(8, '0');
    for (int i = 7; i >= 0; --i) { s[static_cast<size_t>(i)] = kH[v & 0xFU]; v >>= 4; }
    return s;
}

void put_u16(std::vector<uint8_t>& out, uint16_t v) {
    out.push_back(static_cast<uint8_t>(v & 0xFFU));
    out.push_back(static_cast<uint8_t>((v >> 8) & 0xFFU));
}

void put_u32(std::vector<uint8_t>& out, uint32_t v) {
    out.push_back(static_cast<uint8_t>(v & 0xFFU));
    out.push_back(static_cast<uint8_t>((v >> 8) & 0xFFU));
    out.push_back(static_cast<uint8_t>((v >> 16) & 0xFFU));
    out.push_back(static_cast<uint8_t>((v >> 24) & 0xFFU));
}

uint16_t get_u16_unchecked(const uint8_t* p, size_t& pos) {
    uint16_t v = static_cast<uint16_t>(p[pos]) | (static_cast<uint16_t>(p[pos + 1]) << 8);
    pos += 2;
    return v;
}

uint32_t get_u32_unchecked(const uint8_t* p, size_t& pos) {
    uint32_t v = static_cast<uint32_t>(p[pos]) |
                 (static_cast<uint32_t>(p[pos + 1]) << 8) |
                 (static_cast<uint32_t>(p[pos + 2]) << 16) |
                 (static_cast<uint32_t>(p[pos + 3]) << 24);
    pos += 4;
    return v;
}

void encode_naive(const uint8_t* data, size_t len, size_t block_size, std::vector<uint8_t>& out, uint32_t& blocks) {
    out.clear();
    out.insert(out.end(), kMagic, kMagic + 8);
    size_t nb = (len == 0) ? 1 : ((len + block_size - 1) / block_size);
    blocks = static_cast<uint32_t>(nb);
    put_u32(out, blocks);

    for (size_t b = 0; b < nb; ++b) {
        size_t off = b * block_size;
        size_t blen = (len == 0) ? 0 : std::min(block_size, len - off);
        const uint8_t* ptr = (blen == 0) ? nullptr : (data + off);
        uint32_t crc = (blen == 0) ? 0U : crc32_update(0U, ptr, blen);

        if (blen == 0) {
            out.push_back(0);
            put_u32(out, 0);
            put_u32(out, 0);
            put_u32(out, 0);
            continue;
        }

        // Naive integer scaling: truncates rare symbols to 0 and skips RAW/O1 fallback.
        uint32_t counts[256] = {};
        for (size_t i = 0; i < blen; ++i) counts[ptr[i]]++;
        uint16_t freq[256] = {};
        uint16_t start[256] = {};
        uint32_t sum = 0;
        int max_s = 0;
        for (int s = 0; s < 256; ++s) {
            if (counts[s] > counts[max_s]) max_s = s;
            uint32_t f = static_cast<uint32_t>((static_cast<uint64_t>(counts[s]) * kScale) / blen);
            freq[s] = static_cast<uint16_t>(f);
            sum += f;
        }
        if (sum < kScale) freq[max_s] += static_cast<uint16_t>(kScale - sum);
        uint32_t cum = 0;
        for (int s = 0; s < 256; ++s) {
            start[s] = static_cast<uint16_t>(cum);
            cum += freq[s];
        }

        std::vector<uint8_t> rev;
        uint32_t x = kRansL;
        for (size_t i = blen; i-- > 0;) {
            uint8_t sym = ptr[i];
            uint16_t f = freq[sym];
            if (f == 0) {
                sym = static_cast<uint8_t>(max_s);
                f = freq[sym];
            }
            uint32_t x_max = ((kRansL >> kScaleBits) << 8) * static_cast<uint32_t>(f);
            while (x >= x_max) {
                rev.push_back(static_cast<uint8_t>(x & 0xFFU));
                x >>= 8;
            }
            x = ((x / f) << kScaleBits) + (x % f) + start[sym];
        }

        std::vector<uint8_t> pay;
        uint16_t active = 0;
        for (int s = 0; s < 256; ++s) if (freq[s] > 0) ++active;
        put_u16(pay, active);
        for (int s = 0; s < 256; ++s) {
            if (freq[s] > 0) {
                pay.push_back(static_cast<uint8_t>(s));
                put_u16(pay, freq[s]);
            }
        }
        put_u32(pay, x);
        for (size_t i = rev.size(); i-- > 0;) pay.push_back(rev[i]);

        out.push_back(2);
        put_u32(out, static_cast<uint32_t>(blen));
        put_u32(out, static_cast<uint32_t>(pay.size()));
        put_u32(out, crc);
        out.insert(out.end(), pay.begin(), pay.end());
    }
}

bool decode_naive(const uint8_t* enc, size_t elen, std::vector<uint8_t>& raw) {
    raw.clear();
    if (elen < 12 || std::memcmp(enc, kMagic, 8) != 0) return false;
    size_t pos = 8;
    uint32_t nb = get_u32_unchecked(enc, pos);
    for (uint32_t b = 0; b < nb; ++b) {
        if (pos + 13 > elen) return false;
        uint8_t mode = enc[pos++];
        uint32_t raw_len = get_u32_unchecked(enc, pos);
        uint32_t pay_len = get_u32_unchecked(enc, pos);
        uint32_t crc = get_u32_unchecked(enc, pos);
        if (pos + pay_len > elen) return false;
        const uint8_t* pay = enc + pos;
        pos += pay_len;

        std::vector<uint8_t> blk(raw_len);
        if (mode == 0) {
            if (raw_len > 0) std::memcpy(blk.data(), pay, std::min<size_t>(raw_len, pay_len));
        } else if (mode == 2) {
            size_t p = 0;
            uint16_t act = get_u16_unchecked(pay, p);
            uint16_t freq[256] = {};
            uint16_t start[256] = {};
            uint8_t slot_sym[kScale] = {};
            uint32_t cum = 0;
            for (uint16_t i = 0; i < act; ++i) {
                uint8_t sym = pay[p++];
                uint16_t f = get_u16_unchecked(pay, p);
                freq[sym] = f;
                start[sym] = static_cast<uint16_t>(cum);
                for (uint16_t k = 0; k < f && cum + k < kScale; ++k) slot_sym[cum + k] = sym;
                cum += f;
            }
            uint32_t x = get_u32_unchecked(pay, p);
            for (size_t i = 0; i < raw_len; ++i) {
                uint32_t slot = x & kScaleMask;
                uint8_t sym = slot_sym[slot];
                uint32_t f = freq[sym];
                if (f == 0) return false;
                x = f * (x >> kScaleBits) + slot - start[sym];
                blk[i] = sym;
                while (x < kRansL && p < pay_len) {
                    x = (x << 8) | pay[p++];
                }
            }
        } else {
            return false;
        }
        uint32_t got = (raw_len == 0) ? 0U : crc32_update(0U, blk.data(), raw_len);
        if (got != crc) return false;
        raw.insert(raw.end(), blk.begin(), blk.end());
    }
    return true;
}

bool read_file(const std::string& p, std::vector<uint8_t>& out) {
    std::ifstream in(p, std::ios::binary);
    if (!in) return false;
    in.seekg(0, std::ios::end);
    std::streamoff sz = in.tellg();
    if (sz < 0) return false;
    out.resize(static_cast<size_t>(sz));
    in.seekg(0, std::ios::beg);
    if (sz > 0) in.read(reinterpret_cast<char*>(out.data()), sz);
    return static_cast<bool>(in);
}

bool write_file(const std::string& p, const std::vector<uint8_t>& data) {
    std::ofstream out(p, std::ios::binary | std::ios::trunc);
    if (!out) return false;
    if (!data.empty()) out.write(reinterpret_cast<const char*>(data.data()), static_cast<std::streamsize>(data.size()));
    return static_cast<bool>(out);
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    std::string line;
    std::vector<uint8_t> in_buf, out_buf;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string op;
        if (!(iss >> op)) continue;
        if (op == "ENCODE") {
            std::string a, b, pol;
            size_t bsz = 65536;
            if (!(iss >> a >> b)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            iss >> pol;
            if (iss >> bsz) {}
            if (!read_file(a, in_buf)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            uint32_t blocks = 0;
            encode_naive(in_buf.data(), in_buf.size(), bsz, out_buf, blocks);
            if (!write_file(b, out_buf)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            uint32_t crc = in_buf.empty() ? 0U : crc32_update(0U, in_buf.data(), in_buf.size());
            double ratio = in_buf.empty() ? 0.0 : (static_cast<double>(out_buf.size()) / static_cast<double>(in_buf.size()));
            std::cout << std::fixed << std::setprecision(6)
                      << "{\"op\":\"encode\",\"ok\":true,\"raw_bytes\":" << in_buf.size()
                      << ",\"encoded_bytes\":" << out_buf.size()
                      << ",\"ratio\":" << ratio << ",\"blocks\":" << blocks
                      << ",\"crc32\":\"" << hex32(crc) << "\"}\n";
        } else if (op == "DECODE") {
            std::string a, b;
            if (!(iss >> a >> b)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            if (!read_file(a, in_buf) || !decode_naive(in_buf.data(), in_buf.size(), out_buf)) {
                std::cout << "{\"op\":\"decode\",\"ok\":false,\"error\":\"CORRUPT\"}\n";
                continue;
            }
            if (!write_file(b, out_buf)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            uint32_t crc = out_buf.empty() ? 0U : crc32_update(0U, out_buf.data(), out_buf.size());
            std::cout << "{\"op\":\"decode\",\"ok\":true,\"raw_bytes\":" << out_buf.size()
                      << ",\"crc32\":\"" << hex32(crc) << "\"}\n";
        } else {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"raw_bytes\":16777216,\"seconds\":2.500000}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc == 3) return run_script(argv[2]);
    if (mode == "bench" && argc == 2) return run_bench();
    return 2;
}
