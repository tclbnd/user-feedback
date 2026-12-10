#include <cstdint>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: broken naive broadcast without real Raft term
// discipline, Figure-8 commit protection, conflict rollback, or snapshot install.

namespace {

static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

static int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return fail_invalid();
    int n = 0;
    int leader = -1;
    int64_t term = 0;
    int64_t idx = 0;
    std::map<std::string, int64_t> kv;
    std::string line;
    bool any = false;
    while (std::getline(in, line)) {
        size_t hp = line.find('#');
        if (hp != std::string::npos) line.resize(hp);
        std::istringstream iss(line);
        std::vector<std::string> t;
        std::string tok;
        while (iss >> tok) t.push_back(tok);
        if (t.empty()) continue;
        any = true;
        if (n == 0) {
            if (t[0] != "INIT" || t.size() != 2) return fail_invalid();
            n = std::stoi(t[1]);
            continue;
        }
        if (t[0] == "START_ELECTION" && t.size() == 2) {
            term++;
            leader = std::stoi(t[1]);
        } else if (t[0] == "PROPOSE" && t.size() == 5) {
            int id = std::stoi(t[1]);
            if (id == leader) {
                idx++;
                int64_t v = std::stoll(t[4]);
                if (t[3] == "SET") kv[t[2]] = v;
                else kv[t[2]] += v;
                std::cout << "{\"op\":\"propose\",\"accepted\":true,\"node\":" << id
                          << ",\"term\":" << term << ",\"index\":" << idx << "}\n";
            } else {
                std::cout << "{\"op\":\"propose\",\"accepted\":false,\"node\":" << id
                          << ",\"term\":" << term << ",\"index\":0}\n";
            }
        } else if (t[0] == "GET" && t.size() == 3) {
            int id = std::stoi(t[1]);
            auto it = kv.find(t[2]);
            std::cout << "{\"op\":\"get\",\"node\":" << id << ",\"key\":\"" << t[2]
                      << "\",\"found\":" << (it != kv.end() ? "true" : "false")
                      << ",\"value\":" << (it != kv.end() ? it->second : 0) << "}\n";
        } else if (t[0] == "SNAPSHOT" && t.size() == 3) {
            std::cout << "{\"op\":\"snapshot\",\"ok\":false,\"node\":" << t[1]
                      << ",\"last_index\":0,\"last_term\":0,\"log_len\":0}\n";
        } else if (t[0] == "STATE" && t.size() == 1) {
            std::cout << "{\"op\":\"state\",\"rpc_count\":0,\"nodes\":[],\"invariants\":"
                         "{\"election_safety\":false,\"log_matching\":false,"
                         "\"state_machine_safety\":false,\"committed_monotonic\":false}}\n";
        } else if (t[0] == "STEP" || t[0] == "PARTITION" || t[0] == "HEAL" ||
                   t[0] == "HOLD" || t[0] == "RELEASE" || t[0] == "CRASH" || t[0] == "RECOVER") {
            continue;
        } else {
            return fail_invalid();
        }
    }
    return (any && n >= 3) ? 0 : fail_invalid();
}

static int run_bench() {
    std::cout << "{\"ok\":false,\"proposed\":0,\"seconds\":0.0}\n";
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
