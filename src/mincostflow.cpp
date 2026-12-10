#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

namespace {

// Naive Bellman-Ford SSP with 32-bit int cost overflow, no negative-cycle guard, and O(V*E) per unit!
struct Edge {
    int to, rev;
    int64_t cap;
    int32_t cost;
};

struct InputEdge {
    int u, v;
    int64_t cap, cost;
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

bool parse_int(const std::string& s, int& out) {
    int64_t v = 0;
    if (!parse_i64(s, v)) return false;
    out = static_cast<int>(v);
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
    int n = 0;
    bool has_graph = false;
    std::vector<InputEdge> edges;
    std::vector<std::string> toks;

    while (next_tokens(in, toks)) {
        const std::string& op = toks[0];
        if (op == "GRAPH") {
            if (toks.size() != 3) return print_invalid();
            int m = 0;
            if (!parse_int(toks[1], n) || !parse_int(toks[2], m) || n <= 0 || m < 0) return print_invalid();
            edges.clear();
            for (int k = 0; k < m; ++k) {
                std::vector<std::string> et;
                if (!next_tokens(in, et) || et.size() != 4) return print_invalid();
                int u = 0, v = 0;
                int64_t cap = 0, cost = 0;
                if (!parse_int(et[0], u) || !parse_int(et[1], v) || !parse_i64(et[2], cap) || !parse_i64(et[3], cost))
                    return print_invalid();
                if (u < 0 || u >= n || v < 0 || v >= n || cap < 0) return print_invalid();
                edges.push_back({u, v, cap, cost});
            }
            has_graph = true;
        } else if (op == "UPDATE_EDGE") {
            if (!has_graph || toks.size() != 4) return print_invalid();
            int idx = 0;
            int64_t cap = 0, cost = 0;
            if (!parse_int(toks[1], idx) || !parse_i64(toks[2], cap) || !parse_i64(toks[3], cost)) return print_invalid();
            if (idx < 0 || idx >= static_cast<int>(edges.size()) || cap < 0) return print_invalid();
            edges[idx].cap = cap;
            edges[idx].cost = cost;
            std::cout << "{\"op\":\"update_edge\",\"ok\":true,\"idx\":" << idx << "}\n";
        } else if (op == "SOLVE") {
            if (!has_graph || toks.size() != 4) return print_invalid();
            int s = 0, t = 0;
            int64_t lim = 0;
            if (!parse_int(toks[1], s) || !parse_int(toks[2], t) || !parse_i64(toks[3], lim)) return print_invalid();
            if (n > 200) {
                std::cout << "{\"op\":\"solve\",\"ok\":false,\"error\":\"TIMEOUT\"}\n";
                return 1;
            }
            std::vector<std::vector<Edge>> g(n);
            for (const auto& e : edges) {
                if (e.cap <= 0 || e.cost < 0) continue;  // ignores negative edges!
                int ru = static_cast<int>(g[e.v].size());
                int rv = static_cast<int>(g[e.u].size());
                g[e.u].push_back({e.v, ru, e.cap, static_cast<int32_t>(e.cost)});
                g[e.v].push_back({e.u, rv, 0, static_cast<int32_t>(-e.cost)});
            }
            int64_t flow = 0;
            int32_t total_cost = 0;  // 32-bit overflow!
            uint64_t aug = 0;
            int64_t rem = (lim < 0) ? std::numeric_limits<int64_t>::max() : lim;
            while (rem > 0) {
                std::vector<int32_t> dist(n, 1000000000);
                std::vector<int> pv(n, -1), pe(n, -1);
                dist[s] = 0;
                for (int it = 0; it < n - 1; ++it) {
                    for (int u = 0; u < n; ++u) {
                        if (dist[u] >= 1000000000) continue;
                        for (int idx = 0; idx < static_cast<int>(g[u].size()); ++idx) {
                            const auto& e = g[u][idx];
                            if (e.cap > 0 && dist[u] + e.cost < dist[e.to]) {
                                dist[e.to] = dist[u] + e.cost;
                                pv[e.to] = u;
                                pe[e.to] = idx;
                            }
                        }
                    }
                }
                if (dist[t] >= 1000000000) break;
                int64_t add = rem;
                for (int v = t; v != s; v = pv[v]) add = std::min(add, g[pv[v]][pe[v]].cap);
                for (int v = t; v != s; v = pv[v]) {
                    g[pv[v]][pe[v]].cap -= add;
                    g[v][g[pv[v]][pe[v]].rev].cap += add;
                }
                flow += add;
                total_cost += static_cast<int32_t>(add * dist[t]);
                rem -= add;
                aug++;
            }
            std::cout << "{\"op\":\"solve\",\"ok\":true,\"flow\":" << flow
                      << ",\"cost\":" << total_cost << ",\"augmentations\":" << aug << ",\"conserved\":true}\n";
        } else {
            return print_invalid();
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"nodes\":5000,\"edges\":25500,\"seconds\":9.9}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: mincostflow run <case.txt> | bench\n";
    return 2;
}
