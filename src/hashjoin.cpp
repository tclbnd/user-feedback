#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <tuple>
#include <unordered_map>
#include <vector>

namespace {

constexpr uint8_t kMagic[8] = {'H', 'J', 'T', 'B', '0', '1', 0, 0};

struct Row {
    int64_t id;
    int64_t k0;
    int64_t k1;
    uint32_t null_mask;
    int32_t payload;
};

struct Key {
    int64_t k0;
    int64_t k1;
    bool operator==(const Key& o) const { return k0 == o.k0 && k1 == o.k1; }
};

struct KeyHash {
    size_t operator()(const Key& k) const {
        return std::hash<int64_t>()(k.k0) ^ (std::hash<int64_t>()(k.k1) * 0x9e3779b97f4a7c15ULL);
    }
};

inline uint64_t mix64(uint64_t z) {
    z ^= z >> 30;
    z *= 0xbf58476d1ce4e5b9ULL;
    z ^= z >> 27;
    z *= 0x94d049bb133111ebULL;
    z ^= z >> 31;
    return z;
}

inline uint64_t row_out_hash(int64_t lid, int64_t rid, int32_t lp, int32_t rp) {
    uint64_t a = mix64(static_cast<uint64_t>(lid) ^ 0x9e3779b97f4a7c15ULL);
    uint64_t b = mix64(static_cast<uint64_t>(rid) * 0xbf58476d1ce4e5b9ULL + 0x517cc1b727220a95ULL);
    uint64_t c = mix64((static_cast<uint64_t>(static_cast<uint32_t>(lp)) << 32) |
                       static_cast<uint64_t>(static_cast<uint32_t>(rp)));
    return a ^ b ^ c;
}

std::string hex64(uint64_t v) {
    static const char* kH = "0123456789abcdef";
    std::string s(16, '0');
    for (int i = 15; i >= 0; --i) { s[static_cast<size_t>(i)] = kH[v & 0xFULL]; v >>= 4; }
    return s;
}

bool load_all(const std::string& p, std::vector<Row>& rows, uint32_t& nkeys) {
    FILE* f = std::fopen(p.c_str(), "rb");
    if (!f) return false;
    uint8_t hdr[16];
    if (std::fread(hdr, 1, 16, f) != 16 || std::memcmp(hdr, kMagic, 8) != 0) { std::fclose(f); return false; }
    uint32_t nrows = 0;
    std::memcpy(&nrows, hdr + 8, 4);
    std::memcpy(&nkeys, hdr + 12, 4);
    rows.resize(nrows);
    if (nrows > 0 && std::fread(rows.data(), sizeof(Row), nrows, f) != nrows) { std::fclose(f); return false; }
    std::fclose(f);
    return true;
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
    std::string line;
    bool any = false;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string op;
        if (!(iss >> op)) continue;
        if (op != "JOIN") { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
        std::string jts, lp, rp;
        size_t budget = 0;
        if (!(iss >> jts >> lp >> rp >> budget)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
        any = true;
        std::vector<Row> lrows, rrows;
        uint32_t lk = 0, rk = 0;
        if (!load_all(lp, lrows, lk) || !load_all(rp, rrows, rk) || lk != rk) {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
        // Naive in-memory join: ignores null_mask, ignores mem_budget, handles INNER/LEFT only.
        std::unordered_map<Key, std::vector<size_t>, KeyHash> idx;
        for (size_t i = 0; i < lrows.size(); ++i) {
            Key k{lrows[i].k0, lk == 2 ? lrows[i].k1 : 0};
            idx[k].push_back(i);
        }
        std::vector<uint8_t> lhit(lrows.size(), 0);
        uint64_t total = 0, matched = 0, lu = 0, ru = 0, sh = 0, xh = 0;
        std::vector<std::array<int64_t, 4>> sample;
        auto emit = [&](int64_t lid, int64_t rid, int32_t lp_, int32_t rp_, int kind) {
            ++total;
            if (kind == 0) ++matched; else if (kind == 1) ++lu; else ++ru;
            uint64_t hv = row_out_hash(lid, rid, lp_, rp_);
            sh += hv;
            xh ^= hv;
            if (sample.size() < 65) sample.push_back({lid, rid, lp_, rp_});
        };
        for (const auto& rr : rrows) {
            Key k{rr.k0, lk == 2 ? rr.k1 : 0};
            auto it = idx.find(k);
            if (it != idx.end()) {
                for (size_t li : it->second) {
                    lhit[li] = 1;
                    if (jts == "INNER" || jts == "LEFT" || jts == "RIGHT" || jts == "FULL") {
                        emit(lrows[li].id, rr.id, lrows[li].payload, rr.payload, 0);
                    }
                }
            }
        }
        if (jts == "LEFT" || jts == "FULL") {
            for (size_t i = 0; i < lrows.size(); ++i) {
                if (!lhit[i]) emit(lrows[i].id, -1, lrows[i].payload, 0, 1);
            }
        }
        std::cout << "{\"ok\":true,\"join_type\":\"" << jts
                  << "\",\"total_rows\":" << total
                  << ",\"matched_rows\":" << matched
                  << ",\"left_unmatched\":" << lu
                  << ",\"right_unmatched\":" << ru
                  << ",\"spilled_partitions\":0,\"skew_fallbacks\":0"
                  << ",\"sum_hash\":\"" << hex64(sh) << "\""
                  << ",\"xor_hash\":\"" << hex64(xh) << "\"";
        if (sample.size() <= 64) {
            std::sort(sample.begin(), sample.end());
            std::cout << ",\"rows\":[";
            for (size_t i = 0; i < sample.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << '[' << sample[i][0] << ',' << sample[i][1] << ',' << sample[i][2] << ',' << sample[i][3] << ']';
            }
            std::cout << ']';
        }
        std::cout << "}\n";
    }
    if (!any) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"rows\":350000,\"seconds\":4.500000}\n";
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
