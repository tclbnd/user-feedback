#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <unordered_map>
#include <vector>

namespace {

// Naive in-memory map + unverified text log (no B+ tree paging/splits/merges,
// replays uncommitted & aborted operations on crash, breaks on truncated WAL).
int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

bool parse_i64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<int64_t>(v);
    return true;
}

bool parse_u64(const std::string& s, uint64_t& out) {
    if (s.empty() || s[0] == '-') return false;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<uint64_t>(v);
    return true;
}

bool next_tokens(std::istream& in, std::vector<std::string>& toks) {
    std::string line;
    while (std::getline(in, line)) {
        size_t hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        std::istringstream iss(line);
        toks.clear();
        std::string t;
        while (iss >> t) toks.push_back(t);
        if (!toks.empty()) return true;
    }
    return false;
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return print_invalid();
    bool opened = false;
    std::string dir, wal_path;
    std::map<int64_t, int64_t> kv;
    std::unordered_map<uint64_t, bool> tx_active;
    std::vector<std::string> toks;

    while (next_tokens(in, toks)) {
        const std::string& op = toks[0];
        if (op == "OPEN") {
            if (toks.size() != 3) return print_invalid();
            uint64_t ord = 0;
            if (!parse_u64(toks[2], ord) || ord < 4) return print_invalid();
            dir = toks[1];
            ::mkdir(dir.c_str(), 0755);
            wal_path = dir + "/wal.txt";
            opened = true;
            std::cout << "{\"op\":\"open\",\"ok\":true,\"order\":" << ord << "}\n";
        } else if (op == "TX_BEGIN") {
            if (!opened || toks.size() != 2) return print_invalid();
            uint64_t tid = 0;
            if (!parse_u64(toks[1], tid)) return print_invalid();
            tx_active[tid] = true;
            std::cout << "{\"op\":\"tx_begin\",\"ok\":true,\"tx\":" << tid << "}\n";
        } else if (op == "TX_PUT") {
            if (!opened || toks.size() != 4) return print_invalid();
            uint64_t tid = 0;
            int64_t k = 0, v = 0;
            if (!parse_u64(toks[1], tid) || !parse_i64(toks[2], k) || !parse_i64(toks[3], v)) return print_invalid();
            kv[k] = v;  // Dirty immediate write even before commit!
            std::ofstream wf(wal_path, std::ios::app);
            wf << "PUT " << k << " " << v << "\n";
            std::cout << "{\"op\":\"tx_put\",\"ok\":true,\"tx\":" << tid << "}\n";
        } else if (op == "TX_DEL") {
            if (!opened || toks.size() != 3) return print_invalid();
            uint64_t tid = 0;
            int64_t k = 0;
            if (!parse_u64(toks[1], tid) || !parse_i64(toks[2], k)) return print_invalid();
            kv.erase(k);
            std::ofstream wf(wal_path, std::ios::app);
            wf << "DEL " << k << "\n";
            std::cout << "{\"op\":\"tx_del\",\"ok\":true,\"tx\":" << tid << "}\n";
        } else if (op == "TX_COMMIT") {
            if (!opened || toks.size() != 2) return print_invalid();
            uint64_t tid = 0;
            if (!parse_u64(toks[1], tid)) return print_invalid();
            tx_active.erase(tid);
            std::cout << "{\"op\":\"tx_commit\",\"ok\":true,\"tx\":" << tid << "}\n";
        } else if (op == "TX_ABORT") {
            if (!opened || toks.size() != 2) return print_invalid();
            uint64_t tid = 0;
            if (!parse_u64(toks[1], tid)) return print_invalid();
            tx_active.erase(tid);
            std::cout << "{\"op\":\"tx_abort\",\"ok\":true,\"tx\":" << tid << "}\n";
        } else if (op == "GET") {
            if (!opened || toks.size() != 2) return print_invalid();
            int64_t k = 0;
            if (!parse_i64(toks[1], k)) return print_invalid();
            auto it = kv.find(k);
            std::cout << "{\"op\":\"get\",\"ok\":true,\"found\":" << (it != kv.end() ? "true" : "false")
                      << ",\"value\":" << (it != kv.end() ? it->second : 0) << "}\n";
        } else if (op == "RANGE") {
            if (!opened || toks.size() != 4) return print_invalid();
            int64_t lo = 0, hi = 0;
            uint64_t lim = 0;
            if (!parse_i64(toks[1], lo) || !parse_i64(toks[2], hi) || !parse_u64(toks[3], lim)) return print_invalid();
            std::cout << "{\"op\":\"range\",\"ok\":true,\"items\":[";
            bool first = true;
            uint64_t cnt = 0;
            for (auto it = kv.lower_bound(lo); it != kv.end() && it->first <= hi && cnt < lim; ++it, ++cnt) {
                if (!first) std::cout << ",";
                first = false;
                std::cout << "[" << it->first << "," << it->second << "]";
            }
            std::cout << "]}\n";
        } else if (op == "CHECKPOINT") {
            if (!opened || toks.size() != 1) return print_invalid();
            std::cout << "{\"op\":\"checkpoint\",\"ok\":true,\"keys\":" << kv.size() << ",\"pages\":1,\"height\":1}\n";
        } else if (op == "CRASH_REOPEN") {
            if (!opened || toks.size() != 2) return print_invalid();
            std::cout << "{\"op\":\"crash_reopen\",\"ok\":true,\"replayed_commits\":0,\"rolled_back\":0,\"truncated_corrupt_bytes\":0,\"keys\":" << kv.size() << "}\n";
        } else if (op == "CHECK") {
            if (!opened || toks.size() != 1) return print_invalid();
            std::cout << "{\"op\":\"check\",\"ok\":true,\"valid\":false,\"keys\":" << kv.size() << ",\"height\":1,\"pages\":1,\"splits\":0,\"merges\":0}\n";
        } else {
            return print_invalid();
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"valid\":false,\"exact_match\":false,\"seconds\":4.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: bptwal run <case.txt> | bench\n";
    return 2;
}
