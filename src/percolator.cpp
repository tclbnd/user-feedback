#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

// Naive direct-write store without multi-versioning, locks, or 2PC primary arbitration:
// - Writes immediately mutate visible state on SET/PREWRITE (causes torn half-commits on crash!)
// - Orphan locks are never expired or resolved (causes permanent LOCKED stalls!)
// - Ignores write-write conflicts from concurrent transactions (causes lost updates!)
struct Tx {
    uint64_t start_ts = 0;
    std::map<std::string, int64_t> buf;
    std::string primary;
    bool crashed = false;
};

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
    bool initialized = false;
    uint64_t tso = 1;
    uint64_t now_ms = 0;
    std::unordered_map<std::string, int64_t> kv;
    std::unordered_map<std::string, bool> locked;
    std::unordered_map<std::string, Tx> txns;
    std::vector<std::string> toks;

    while (next_tokens(in, toks)) {
        const std::string& op = toks[0];
        if (op == "INIT") {
            if (toks.size() != 3) return print_invalid();
            uint64_t ns = 0, ttl = 0;
            if (!parse_u64(toks[1], ns) || !parse_u64(toks[2], ttl) || ns == 0 || ttl == 0) return print_invalid();
            initialized = true;
            kv.clear();
            locked.clear();
            txns.clear();
            std::cout << "{\"op\":\"init\",\"ok\":true,\"shards\":" << ns << ",\"ttl\":" << ttl << "}\n";
        } else if (op == "PUT_INIT") {
            if (!initialized || toks.size() != 3) return print_invalid();
            int64_t v = 0;
            if (!parse_i64(toks[2], v)) return print_invalid();
            kv[toks[1]] = v;
            std::cout << "{\"op\":\"put_init\",\"ok\":true,\"key\":\"" << toks[1] << "\",\"value\":" << v << "}\n";
        } else if (op == "TICK") {
            if (!initialized || toks.size() != 2) return print_invalid();
            uint64_t dt = 0;
            if (!parse_u64(toks[1], dt)) return print_invalid();
            now_ms += dt;
            std::cout << "{\"op\":\"tick\",\"ok\":true,\"now\":" << now_ms << "}\n";
        } else if (op == "BEGIN") {
            if (!initialized || toks.size() != 2 || txns.count(toks[1])) return print_invalid();
            txns[toks[1]] = Tx{++tso, {}, "", false};
            std::cout << "{\"op\":\"begin\",\"ok\":true,\"tx\":\"" << toks[1] << "\",\"start_ts\":" << tso << "}\n";
        } else if (op == "GET") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) return print_invalid();
            if (locked[toks[2]]) {
                std::cout << "{\"op\":\"get\",\"ok\":false,\"tx\":\"" << toks[1]
                          << "\",\"key\":\"" << toks[2] << "\",\"error\":\"LOCKED\"}\n";
            } else {
                auto& tx = txns[toks[1]];
                if (tx.buf.count(toks[2])) {
                    std::cout << "{\"op\":\"get\",\"ok\":true,\"tx\":\"" << toks[1]
                              << "\",\"key\":\"" << toks[2] << "\",\"found\":true,\"value\":" << tx.buf[toks[2]] << "}\n";
                } else {
                    auto it = kv.find(toks[2]);
                    std::cout << "{\"op\":\"get\",\"ok\":true,\"tx\":\"" << toks[1]
                              << "\",\"key\":\"" << toks[2] << "\",\"found\":" << (it != kv.end() ? "true" : "false")
                              << ",\"value\":" << (it != kv.end() ? it->second : 0) << "}\n";
                }
            }
        } else if (op == "SET") {
            if (!initialized || toks.size() != 4 || !txns.count(toks[1])) return print_invalid();
            int64_t v = 0;
            if (!parse_i64(toks[3], v)) return print_invalid();
            txns[toks[1]].buf[toks[2]] = v;
            std::cout << "{\"op\":\"set\",\"ok\":true,\"tx\":\"" << toks[1] << "\",\"key\":\"" << toks[2] << "\"}\n";
        } else if (op == "PREWRITE") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) return print_invalid();
            auto& tx = txns[toks[1]];
            tx.primary = toks[2];
            for (const auto& e : tx.buf) locked[e.first] = true;
            std::cout << "{\"op\":\"prewrite\",\"ok\":true,\"tx\":\"" << toks[1] << "\"}\n";
        } else if (op == "COMMIT_PRIMARY") {
            if (!initialized || toks.size() != 2 || !txns.count(toks[1])) return print_invalid();
            auto& tx = txns[toks[1]];
            kv[tx.primary] = tx.buf[tx.primary];
            locked[tx.primary] = false;
            std::cout << "{\"op\":\"commit_primary\",\"ok\":true,\"tx\":\"" << toks[1] << "\",\"commit_ts\":" << (++tso) << "}\n";
        } else if (op == "COMMIT_SECONDARY") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) return print_invalid();
            auto& tx = txns[toks[1]];
            kv[toks[2]] = tx.buf[toks[2]];
            locked[toks[2]] = false;
            std::cout << "{\"op\":\"commit_secondary\",\"ok\":true,\"tx\":\"" << toks[1] << "\",\"key\":\"" << toks[2] << "\"}\n";
        } else if (op == "COMMIT") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) return print_invalid();
            auto& tx = txns[toks[1]];
            for (const auto& e : tx.buf) {
                kv[e.first] = e.second;
                locked[e.first] = false;
            }
            std::cout << "{\"op\":\"commit\",\"ok\":true,\"tx\":\"" << toks[1] << "\",\"commit_ts\":" << (++tso) << "}\n";
        } else if (op == "CRASH_TX") {
            if (!initialized || toks.size() != 2 || !txns.count(toks[1])) return print_invalid();
            txns[toks[1]].crashed = true;
            std::cout << "{\"op\":\"crash_tx\",\"ok\":true,\"tx\":\"" << toks[1] << "\"}\n";
        } else if (op == "READ_SNAP") {
            if (!initialized || toks.size() != 2) return print_invalid();
            if (locked[toks[1]]) {
                std::cout << "{\"op\":\"read_snap\",\"ok\":false,\"key\":\"" << toks[1] << "\",\"error\":\"LOCKED\"}\n";
            } else {
                auto it = kv.find(toks[1]);
                std::cout << "{\"op\":\"read_snap\",\"ok\":true,\"key\":\"" << toks[1]
                          << "\",\"found\":" << (it != kv.end() ? "true" : "false")
                          << ",\"value\":" << (it != kv.end() ? it->second : 0) << "}\n";
            }
        } else if (op == "AUDIT_SUM") {
            if (!initialized || toks.size() != 3) return print_invalid();
            uint64_t cnt = 0;
            if (!parse_u64(toks[2], cnt) || cnt == 0) return print_invalid();
            int64_t sum = 0;
            bool is_locked = false;
            for (uint64_t i = 0; i < cnt; ++i) {
                std::string k = toks[1] + std::to_string(i);
                if (locked[k]) { is_locked = true; break; }
                auto it = kv.find(k);
                if (it != kv.end()) sum += it->second;
            }
            if (is_locked) std::cout << "{\"op\":\"audit_sum\",\"ok\":false,\"error\":\"LOCKED\"}\n";
            else std::cout << "{\"op\":\"audit_sum\",\"ok\":true,\"sum\":" << sum << ",\"roll_forwards\":0,\"roll_backs\":0}\n";
        } else {
            return print_invalid();
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"shards\":16,\"txns\":40000,\"conserved\":false,\"torn_reads\":999,\"seconds\":2.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: percolator run <case.txt> | bench\n";
    return 2;
}
