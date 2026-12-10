#include <cstdint>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

// Single-level read/write lock table without multi-granularity compatibility,
// hierarchy checks, anti-starvation queue, or cycle deadlock detection.
struct Entry {
    std::map<int64_t, std::string> holders;
};

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
    std::unordered_map<std::string, Entry> tbl;
    std::unordered_map<int64_t, std::vector<std::string>> held;
    std::string line;
    bool any = false;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string op;
        if (!(iss >> op)) continue;
        any = true;
        if (op == "BEGIN") {
            int64_t txn = 0;
            if (!(iss >> txn) || txn <= 0) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            held[txn];
        } else if (op == "LOCK") {
            int64_t txn = 0;
            std::string res, mode;
            if (!(iss >> txn >> res >> mode) || txn <= 0) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            auto& q = tbl[res];
            bool conflict = false;
            for (const auto& kv : q.holders) {
                if (kv.first == txn) continue;
                if (mode == "X" || kv.second == "X") conflict = true;
            }
            if (!conflict) {
                q.holders[txn] = mode;
                held[txn].push_back(res);
                std::cout << "{\"op\":\"lock\",\"txn\":" << txn << ",\"res\":\"" << res
                          << "\",\"mode\":\"" << mode << "\",\"status\":\"GRANTED\",\"aborted\":[],\"woken\":[]}\n";
            } else {
                std::cout << "{\"op\":\"lock\",\"txn\":" << txn << ",\"res\":\"" << res
                          << "\",\"mode\":\"" << mode << "\",\"status\":\"WAITING\",\"aborted\":[],\"woken\":[]}\n";
            }
        } else if (op == "COMMIT" || op == "ABORT") {
            int64_t txn = 0;
            if (!(iss >> txn) || txn <= 0) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            size_t rel = 0;
            for (const auto& r : held[txn]) {
                if (tbl[r].holders.erase(txn)) ++rel;
            }
            held[txn].clear();
            std::cout << "{\"op\":\"" << (op == "COMMIT" ? "commit" : "abort")
                      << "\",\"txn\":" << txn << ",\"released\":" << rel << ",\"woken\":[]}\n";
        } else if (op == "STATE") {
            std::string res;
            if (!(iss >> res)) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            std::cout << "{\"op\":\"state\",\"res\":\"" << res << "\",\"holders\":[";
            bool first = true;
            for (const auto& kv : tbl[res].holders) {
                if (!first) std::cout << ',';
                first = false;
                std::cout << '[' << kv.first << ",\"" << kv.second << "\"]";
            }
            std::cout << "],\"waiters\":[]}\n";
        } else {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
    }
    if (!any) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"threads\":8,\"lock_ops\":0,\"seconds\":2.000000}\n";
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
