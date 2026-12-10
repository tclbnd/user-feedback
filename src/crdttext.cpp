#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: naive position-based string editor without RGA IDs,
// causal buffering, idempotency, or tombstones. Diverges on concurrent/out-of-order ops.

namespace {

static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

static int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return fail_invalid();
    std::vector<std::string> docs;
    size_t seq = 0;
    std::string raw;
    bool inited = false;
    while (std::getline(in, raw)) {
        size_t hp = raw.find('#');
        if (hp != std::string::npos) raw.resize(hp);
        std::istringstream iss(raw);
        std::vector<std::string> t;
        std::string tok;
        while (iss >> tok) t.push_back(tok);
        if (t.empty()) continue;
        if (!inited) {
            if (t[0] != "INIT" || t.size() != 2) return fail_invalid();
            int n = std::stoi(t[1]);
            docs.assign(static_cast<size_t>(n), "");
            inited = true;
            continue;
        }
        if (t[0] == "LOCAL_INS" && t.size() == 4) {
            size_t r = static_cast<size_t>(std::stoi(t[1]));
            size_t pos = static_cast<size_t>(std::stoi(t[2]));
            if (r >= docs.size() || pos > docs[r].size()) return fail_invalid();
            docs[r].insert(pos, t[3]);
            size_t f = seq + 1;
            seq += t[3].size();
            std::cout << "{\"op\":\"local_ins\",\"replica\":" << r
                      << ",\"first_seq\":" << f << ",\"last_seq\":" << seq
                      << ",\"count\":" << t[3].size() << "}\n";
        } else if (t[0] == "LOCAL_DEL" && t.size() == 4) {
            size_t r = static_cast<size_t>(std::stoi(t[1]));
            size_t pos = static_cast<size_t>(std::stoi(t[2]));
            size_t cnt = static_cast<size_t>(std::stoi(t[3]));
            if (r >= docs.size() || pos + cnt > docs[r].size()) return fail_invalid();
            docs[r].erase(pos, cnt);
            size_t f = seq + 1;
            seq += cnt;
            std::cout << "{\"op\":\"local_del\",\"replica\":" << r
                      << ",\"first_seq\":" << f << ",\"last_seq\":" << seq
                      << ",\"count\":" << cnt << "}\n";
        } else if (t[0] == "TEXT" && t.size() == 2) {
            size_t r = static_cast<size_t>(std::stoi(t[1]));
            std::cout << "{\"op\":\"text\",\"replica\":" << r << ",\"text\":\"" << docs[r]
                      << "\",\"len\":" << docs[r].size() << ",\"nodes\":0,\"tombstones\":0,"
                         "\"pending\":0,\"hash\":\"0000000000000000\"}\n";
        } else if (t[0] == "CONVERGED" && t.size() == 1) {
            std::cout << "{\"op\":\"converged\",\"all_equal\":false,\"pending_total\":0,"
                         "\"len\":0,\"hash\":\"0000000000000000\"}\n";
        } else if (t[0] == "DELIVER" || t[0] == "DELIVER_RANGE" || t[0] == "SYNC_ALL") {
            continue;
        } else {
            return fail_invalid();
        }
    }
    return inited ? 0 : fail_invalid();
}

static int run_bench() {
    std::cout << "{\"ok\":false,\"ops\":0,\"seconds\":0.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "run" && argc == 3) return run_script(argv[2]);
    if (cmd == "bench" && argc == 2) return run_bench();
    return 2;
}
