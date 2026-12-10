#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

inline uint64_t mix64(uint64_t z) {
    z ^= z >> 30;
    z *= 0xbf58476d1ce4e5b9ULL;
    z ^= z >> 27;
    z *= 0x94d049bb133111ebULL;
    z ^= z >> 31;
    return z;
}

inline uint64_t kv_hash(int64_t k, int64_t v) {
    return mix64(static_cast<uint64_t>(k) ^ 0x9e3779b97f4a7c15ULL) ^
           mix64(static_cast<uint64_t>(v) * 0xbf58476d1ce4e5b9ULL + 0x517cc1b727220a95ULL);
}

std::string hex64(uint64_t v) {
    static const char* kH = "0123456789abcdef";
    std::string s(16, '0');
    for (int i = 15; i >= 0; --i) { s[static_cast<size_t>(i)] = kH[v & 0xFULL]; v >>= 4; }
    return s;
}

// Single-threaded direct-delete map without epoch retirement or incremental resizing.
int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
    std::unordered_map<int64_t, int64_t> m;
    size_t cap = 16;
    bool init = false;
    std::string line;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string op;
        if (!(iss >> op)) continue;
        if (!init) {
            if (op != "INIT" || !(iss >> cap) || cap < 4) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            init = true;
            continue;
        }
        if (op == "PIN" || op == "UNPIN" || op == "RESIZE_START" || op == "RESIZE_STEP") {
            continue;
        } else if (op == "PUT") {
            int64_t k = 0, v = 0;
            if (!(iss >> k >> v)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            m[k] = v;
        } else if (op == "DEL") {
            int64_t k = 0;
            if (!(iss >> k)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            m.erase(k);
        } else if (op == "GET") {
            int64_t k = 0;
            if (!(iss >> k)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            auto it = m.find(k);
            bool f = (it != m.end());
            std::cout << "{\"op\":\"get\",\"key\":" << k << ",\"found\":" << (f ? "true" : "false")
                      << ",\"val\":" << (f ? it->second : 0) << "}\n";
        } else if (op == "RECLAIM") {
            std::cout << "{\"op\":\"reclaim\",\"epoch\":1,\"freed_now\":0,\"pending_retired\":0,\"total_reclaimed\":0}\n";
        } else if (op == "STATS") {
            std::cout << "{\"op\":\"stats\",\"size\":" << m.size() << ",\"capacity\":" << cap
                      << ",\"resizing\":false,\"resizes_completed\":0,\"epoch\":1,\"pending_retired\":0,\"total_reclaimed\":0,\"active_readers\":0}\n";
        } else if (op == "SNAPSHOT") {
            uint64_t xh = 0;
            for (const auto& kv : m) xh ^= kv_hash(kv.first, kv.second);
            std::cout << "{\"op\":\"snapshot\",\"count\":" << m.size()
                      << ",\"duplicates\":0,\"xor_hash\":\"" << hex64(xh) << "\"}\n";
        } else {
            std::cout << "{\"error\":\"INVALID\"}\n"; return 1;
        }
    }
    if (!init) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"threads\":8,\"total_ops\":0,\"seconds\":2.000000}\n";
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
