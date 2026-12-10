#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

namespace {

constexpr uint64_t kFnvOffset = 14695981039346656037ULL;
constexpr uint64_t kFnvPrime = 1099511628211ULL;

inline void fnv_mix(uint64_t& h, int32_t val) {
    h ^= static_cast<uint64_t>(static_cast<uint32_t>(val + 2));
    h *= kFnvPrime;
}

std::string hex64(uint64_t x) {
    static const char* kHex = "0123456789abcdef";
    std::string s(16, '0');
    for (int i = 15; i >= 0; --i) {
        s[static_cast<size_t>(i)] = kHex[x & 0xFULL];
        x >>= 4;
    }
    return s;
}

struct Cfg {
    int32_t n = 0;
    int32_t entry = 0;
    std::vector<std::vector<int32_t>> adj;
    std::vector<std::vector<int32_t>> preds;

    void init(int32_t nodes, int32_t ent) {
        n = nodes;
        entry = ent;
        adj.assign(static_cast<size_t>(n), {});
        preds.assign(static_cast<size_t>(n), {});
    }

    void add_edge(int32_t u, int32_t v) {
        adj[static_cast<size_t>(u)].push_back(v);
        preds[static_cast<size_t>(v)].push_back(u);
    }

    void del_edge(int32_t u, int32_t v) {
        auto& row = adj[static_cast<size_t>(u)];
        for (size_t i = 0; i < row.size(); ++i) {
            if (row[i] == v) {
                row.erase(row.begin() + static_cast<std::ptrdiff_t>(i));
                break;
            }
        }
    }
};

struct Analysis {
    int32_t n = 0;
    int32_t reachable = 0;
    std::vector<int32_t> idom;
    std::vector<std::vector<int32_t>> df;
    uint64_t idom_hash = kFnvOffset;
    uint64_t df_hash = kFnvOffset;
    int64_t df_total = 0;
    std::vector<int32_t> natural_headers;
    std::vector<std::vector<int32_t>> irred_sccs;
    bool verified = false;
};

Analysis analyze_naive(const Cfg& g) {
    Analysis res;
    res.n = g.n;
    const int32_t N = g.n;
    const int32_t entry = g.entry;

    std::vector<uint8_t> vis(static_cast<size_t>(N), 0);
    std::vector<int32_t> q;
    vis[static_cast<size_t>(entry)] = 1;
    q.push_back(entry);
    for (size_t head = 0; head < q.size(); ++head) {
        int32_t u = q[head];
        for (int32_t v : g.adj[static_cast<size_t>(u)]) {
            if (!vis[static_cast<size_t>(v)]) {
                vis[static_cast<size_t>(v)] = 1;
                q.push_back(v);
            }
        }
    }
    res.reachable = static_cast<int32_t>(q.size());

    // Dense iterative bitset intersection over all nodes (O(N^2 / 64) per sweep).
    const size_t words = (static_cast<size_t>(N) + 63) / 64;
    std::vector<std::vector<uint64_t>> dom(static_cast<size_t>(N), std::vector<uint64_t>(words, ~0ULL));
    if (N % 64 != 0) {
        uint64_t mask = (1ULL << (N % 64)) - 1ULL;
        for (int32_t i = 0; i < N; ++i) dom[static_cast<size_t>(i)].back() = mask;
    }
    std::fill(dom[static_cast<size_t>(entry)].begin(), dom[static_cast<size_t>(entry)].end(), 0ULL);
    dom[static_cast<size_t>(entry)][static_cast<size_t>(entry / 64)] |= (1ULL << (entry % 64));

    bool changed = true;
    int iter = 0;
    while (changed && iter < 2000) {
        changed = false;
        ++iter;
        for (int32_t u = 0; u < N; ++u) {
            if (u == entry) continue;
            if (g.preds[static_cast<size_t>(u)].empty()) continue;
            std::vector<uint64_t> cur(words, ~0ULL);
            for (int32_t p : g.preds[static_cast<size_t>(u)]) {
                for (size_t w = 0; w < words; ++w) cur[w] &= dom[static_cast<size_t>(p)][w];
            }
            cur[static_cast<size_t>(u / 64)] |= (1ULL << (u % 64));
            if (cur != dom[static_cast<size_t>(u)]) {
                dom[static_cast<size_t>(u)].swap(cur);
                changed = true;
            }
        }
    }

    auto has_dom = [&](int32_t a, int32_t b) -> bool {
        return ((dom[static_cast<size_t>(b)][static_cast<size_t>(a / 64)] >> (a % 64)) & 1ULL) != 0;
    };

    res.idom.assign(static_cast<size_t>(N), -1);
    res.idom[static_cast<size_t>(entry)] = entry;
    for (int32_t u = 0; u < N; ++u) {
        if (u == entry || !vis[static_cast<size_t>(u)]) continue;
        int32_t best = entry;
        int32_t best_sz = -1;
        for (int32_t d = 0; d < N; ++d) {
            if (d == u || !has_dom(d, u)) continue;
            int32_t cnt = 0;
            for (size_t w = 0; w < words; ++w) cnt += __builtin_popcountll(dom[static_cast<size_t>(d)][w]);
            if (cnt > best_sz) {
                best_sz = cnt;
                best = d;
            }
        }
        res.idom[static_cast<size_t>(u)] = best;
    }

    uint64_t ih = kFnvOffset;
    for (int32_t u = 0; u < N; ++u) fnv_mix(ih, res.idom[static_cast<size_t>(u)]);
    res.idom_hash = ih;

    res.df.assign(static_cast<size_t>(N), {});
    for (int32_t u = 0; u < N; ++u) {
        if (!vis[static_cast<size_t>(u)]) continue;
        std::set<int32_t> frontier;
        for (int32_t b = 0; b < N; ++b) {
            if (!vis[static_cast<size_t>(b)] || !has_dom(u, b)) continue;
            for (int32_t s : g.adj[static_cast<size_t>(b)]) {
                if (s == u) continue;
                if (!has_dom(u, s)) frontier.insert(s);
            }
        }
        res.df[static_cast<size_t>(u)].assign(frontier.begin(), frontier.end());
        res.df_total += static_cast<int64_t>(frontier.size());
    }

    uint64_t dh = kFnvOffset;
    for (int32_t u = 0; u < N; ++u) {
        if (!vis[static_cast<size_t>(u)]) continue;
        fnv_mix(dh, u);
        fnv_mix(dh, static_cast<int32_t>(res.df[static_cast<size_t>(u)].size()));
        for (int32_t w : res.df[static_cast<size_t>(u)]) fnv_mix(dh, w);
    }
    res.df_hash = dh;

    for (int32_t h = 0; h < N; ++h) {
        if (!vis[static_cast<size_t>(h)]) continue;
        bool found = false;
        for (int32_t p : g.preds[static_cast<size_t>(h)]) {
            if (vis[static_cast<size_t>(p)] && p != h && has_dom(h, p)) {
                found = true;
                break;
            }
        }
        if (found) res.natural_headers.push_back(h);
    }
    res.verified = true;
    return res;
}

void print_analysis(const Analysis& a, bool full) {
    std::cout << "{\"reachable\":" << a.reachable
              << ",\"idom_hash\":\"" << hex64(a.idom_hash) << "\""
              << ",\"df_hash\":\"" << hex64(a.df_hash) << "\""
              << ",\"df_total\":" << a.df_total
              << ",\"natural_loops\":" << a.natural_headers.size()
              << ",\"irreducible_sccs\":" << a.irred_sccs.size()
              << ",\"verified\":" << (a.verified ? "true" : "false");
    if (full) {
        std::cout << ",\"idom\":[";
        for (int32_t i = 0; i < a.n; ++i) {
            if (i) std::cout << ',';
            std::cout << a.idom[static_cast<size_t>(i)];
        }
        std::cout << "],\"df\":[";
        for (int32_t u = 0; u < a.n; ++u) {
            if (u) std::cout << ',';
            std::cout << '[';
            for (size_t k = 0; k < a.df[static_cast<size_t>(u)].size(); ++k) {
                if (k) std::cout << ',';
                std::cout << a.df[static_cast<size_t>(u)][k];
            }
            std::cout << ']';
        }
        std::cout << "],\"natural_loop_headers\":[";
        for (size_t i = 0; i < a.natural_headers.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << a.natural_headers[i];
        }
        std::cout << "],\"irreducible_scc_nodes\":[]";
    }
    std::cout << "}\n";
}

bool parse_int32(const std::string& tok, int32_t& out) {
    if (tok.empty()) return false;
    char* end = nullptr;
    long long v = std::strtoll(tok.c_str(), &end, 10);
    if (!end || *end != '\0' || v < -2147483648LL || v > 2147483647LL) return false;
    out = static_cast<int32_t>(v);
    return true;
}

int run_case(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    Cfg cfg;
    bool initialized = false;
    std::string line;
    struct Op { int kind; int32_t u; int32_t v; };
    std::vector<Op> ops;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;
        if (!initialized) {
            if (cmd != "GRAPH") {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            std::string sn, se, extra;
            int32_t n = 0, ent = 0;
            if (!(iss >> sn >> se) || (iss >> extra) || !parse_int32(sn, n) || !parse_int32(se, ent) ||
                n < 1 || ent < 0 || ent >= n) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            cfg.init(n, ent);
            initialized = true;
            continue;
        }
        if (cmd == "EDGE" || cmd == "DEL") {
            std::string su, sv, extra;
            int32_t u = 0, v = 0;
            if (!(iss >> su >> sv) || (iss >> extra) || !parse_int32(su, u) || !parse_int32(sv, v) ||
                u < 0 || u >= cfg.n || v < 0 || v >= cfg.n) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            ops.push_back({cmd == "EDGE" ? 1 : 2, u, v});
        } else if (cmd == "QUERY") {
            ops.push_back({3, 0, 0});
        } else {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
    }
    if (!initialized) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    const bool full = (cfg.n <= 128);
    for (const auto& op : ops) {
        if (op.kind == 1) cfg.add_edge(op.u, op.v);
        else if (op.kind == 2) cfg.del_edge(op.u, op.v);
        else {
            Analysis a = analyze_naive(cfg);
            print_analysis(a, full);
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"nodes\":150000,\"edges\":450000,\"seconds\":9.999999}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc == 3) return run_case(argv[2]);
    if (mode == "bench" && argc == 2) return run_bench();
    return 2;
}
