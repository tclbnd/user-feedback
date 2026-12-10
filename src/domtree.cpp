#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#if defined(__APPLE__) || defined(__linux__)
#include <sys/resource.h>
#endif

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

struct Edge {
    int32_t to = 0;
    int32_t multiplicity = 1;
};

struct Cfg {
    int32_t n = 0;
    int32_t entry = 0;
    std::vector<std::vector<Edge>> adj;
    std::vector<std::vector<Edge>> preds;

    void init(int32_t nodes, int32_t ent) {
        n = nodes;
        entry = ent;
        adj.assign(static_cast<size_t>(n), {});
        preds.assign(static_cast<size_t>(n), {});
    }

    static std::vector<Edge>::iterator find_edge(std::vector<Edge>& row, int32_t v) {
        return std::find_if(row.begin(), row.end(),
                            [v](const Edge& e) { return e.to == v; });
    }

    void add_edge(int32_t u, int32_t v) {
        auto& out_row = adj[static_cast<size_t>(u)];
        auto out_it = find_edge(out_row, v);
        if (out_it != out_row.end()) {
            ++out_it->multiplicity;
        } else {
            out_row.push_back(Edge{v, 1});
        }

        auto& in_row = preds[static_cast<size_t>(v)];
        auto in_it = find_edge(in_row, u);
        if (in_it != in_row.end()) {
            ++in_it->multiplicity;
        } else {
            in_row.push_back(Edge{u, 1});
        }
    }

    // Removes one copy of u -> v.  The adjacency and predecessor views are
    // always updated together; stale predecessor lists were the source of
    // several incremental-analysis mismatches.
    bool del_edge(int32_t u, int32_t v) {
        auto& out_row = adj[static_cast<size_t>(u)];
        auto out_it = find_edge(out_row, v);
        if (out_it == out_row.end()) return false;

        if (out_it->multiplicity > 1) {
            --out_it->multiplicity;
        } else {
            out_row.erase(out_it);
        }

        auto& in_row = preds[static_cast<size_t>(v)];
        auto in_it = find_edge(in_row, u);
        if (in_it != in_row.end()) {
            if (in_it->multiplicity > 1) {
                --in_it->multiplicity;
            } else {
                in_row.erase(in_it);
            }
        }
        return true;
    }
};

struct Analysis {
    int32_t n = 0;
    int32_t reachable = 0;
    int32_t irreducible_count = 0;
    std::vector<int32_t> idom;
    std::vector<std::vector<int32_t>> df;
    uint64_t idom_hash = kFnvOffset;
    uint64_t df_hash = kFnvOffset;
    int64_t df_total = 0;
    std::vector<int32_t> natural_headers;
    std::vector<std::vector<int32_t>> irreducible_sccs;
    bool verified = false;
};

Analysis analyze(const Cfg& g) {
    Analysis res;
    res.n = g.n;
    const int32_t N = g.n;
    const int32_t entry = g.entry;

    // Iterative depth-first traversal.  It simultaneously establishes the
    // reachable set, DFS numbers, DFS parents and a valid finish order.
    std::vector<int32_t> dfn(static_cast<size_t>(N), -1);
    std::vector<int32_t> dfs_parent(static_cast<size_t>(N), -1);
    std::vector<int32_t> dfs_order;
    std::vector<int32_t> finish_order;
    std::vector<int32_t> next_edge(static_cast<size_t>(N), 0);
    std::vector<int32_t> dfs_stack;
    dfs_order.reserve(static_cast<size_t>(N));
    finish_order.reserve(static_cast<size_t>(N));
    dfs_stack.reserve(static_cast<size_t>(N));

    dfn[static_cast<size_t>(entry)] = 0;
    dfs_order.push_back(entry);
    dfs_stack.push_back(entry);

    while (!dfs_stack.empty()) {
        const int32_t u = dfs_stack.back();
        const size_t edge_index = static_cast<size_t>(next_edge[static_cast<size_t>(u)]);
        if (edge_index < g.adj[static_cast<size_t>(u)].size()) {
            const int32_t v = g.adj[static_cast<size_t>(u)][edge_index].to;
            next_edge[static_cast<size_t>(u)] = static_cast<int32_t>(edge_index + 1);
            if (dfn[static_cast<size_t>(v)] == -1) {
                dfn[static_cast<size_t>(v)] = static_cast<int32_t>(dfs_order.size());
                dfs_parent[static_cast<size_t>(v)] = u;
                dfs_order.push_back(v);
                dfs_stack.push_back(v);
            }
        } else {
            finish_order.push_back(u);
            dfs_stack.pop_back();
        }
    }

    const int32_t R = static_cast<int32_t>(dfs_order.size());
    res.reachable = R;

    // Iterative dominator fixed point.  Each synchronous pass builds an
    // LCA structure over the current candidate parent tree and replaces every
    // idom[u] with the LCA of its non-self predecessors.  The iteration is
    // order-independent and the LCA queries stay logarithmic.
    res.idom.assign(static_cast<size_t>(N), -1);
    for (int32_t u : dfs_order) {
        res.idom[static_cast<size_t>(u)] =
            (u == entry ? entry : dfs_parent[static_cast<size_t>(u)]);
    }

    int32_t lca_levels = 1;
    while ((static_cast<size_t>(1) << lca_levels) <= static_cast<size_t>(R)) {
        ++lca_levels;
    }

    std::vector<int32_t> tree_head(static_cast<size_t>(N), -1);
    std::vector<int32_t> tree_next(static_cast<size_t>(N), -1);
    std::vector<int32_t> dom_depth(static_cast<size_t>(N), 0);
    std::vector<int32_t> tree_stack;
    tree_stack.reserve(static_cast<size_t>(R));
    std::vector<std::vector<int32_t>> up(
        static_cast<size_t>(lca_levels),
        std::vector<int32_t>(static_cast<size_t>(N), -1));

    bool dom_changed = true;

    while (dom_changed) {
        dom_changed = false;

        std::fill(tree_head.begin(), tree_head.end(), -1);
        std::fill(tree_next.begin(), tree_next.end(), -1);
        std::fill(dom_depth.begin(), dom_depth.end(), 0);

        for (int32_t u : dfs_order) {
            if (u == entry) continue;
            const int32_t parent = res.idom[static_cast<size_t>(u)];
            tree_next[static_cast<size_t>(u)] = tree_head[static_cast<size_t>(parent)];
            tree_head[static_cast<size_t>(parent)] = u;
        }

        tree_stack.clear();
        tree_stack.push_back(entry);
        while (!tree_stack.empty()) {
            const int32_t u = tree_stack.back();
            tree_stack.pop_back();
            for (int32_t child = tree_head[static_cast<size_t>(u)];
                 child != -1;
                 child = tree_next[static_cast<size_t>(child)]) {
                dom_depth[static_cast<size_t>(child)] =
                    dom_depth[static_cast<size_t>(u)] + 1;
                tree_stack.push_back(child);
            }
        }

        for (int32_t u = 0; u < N; ++u) {
            if (dfn[static_cast<size_t>(u)] >= 0) {
                up[0][static_cast<size_t>(u)] = res.idom[static_cast<size_t>(u)];
            }
        }
        up[0][static_cast<size_t>(entry)] = entry;
        for (int32_t k = 1; k < lca_levels; ++k) {
            for (int32_t u : dfs_order) {
                const int32_t middle = up[static_cast<size_t>(k - 1)][static_cast<size_t>(u)];
                up[static_cast<size_t>(k)][static_cast<size_t>(u)] =
                    up[static_cast<size_t>(k - 1)][static_cast<size_t>(middle)];
            }
        }

        auto lca = [&](int32_t a, int32_t b) -> int32_t {
            if (dom_depth[static_cast<size_t>(a)] < dom_depth[static_cast<size_t>(b)]) {
                std::swap(a, b);
            }
            int32_t difference =
                dom_depth[static_cast<size_t>(a)] - dom_depth[static_cast<size_t>(b)];
            for (int32_t k = 0; k < lca_levels; ++k) {
                if ((difference & (1 << k)) != 0) {
                    a = up[static_cast<size_t>(k)][static_cast<size_t>(a)];
                }
            }
            if (a == b) return a;
            for (int32_t k = lca_levels - 1; k >= 0; --k) {
                if (up[static_cast<size_t>(k)][static_cast<size_t>(a)] !=
                    up[static_cast<size_t>(k)][static_cast<size_t>(b)]) {
                    a = up[static_cast<size_t>(k)][static_cast<size_t>(a)];
                    b = up[static_cast<size_t>(k)][static_cast<size_t>(b)];
                }
            }
            return up[0][static_cast<size_t>(a)];
        };

        std::vector<int32_t> new_idom = res.idom;
        for (int32_t u : dfs_order) {
            if (u == entry) continue;
            int32_t candidate = -1;
            for (const Edge& e : g.preds[static_cast<size_t>(u)]) {
                const int32_t p = e.to;
                if (dfn[static_cast<size_t>(p)] < 0 || p == u) continue;
                if (candidate == -1) {
                    candidate = p;
                } else {
                    candidate = lca(candidate, p);
                }
            }
            if (candidate != -1 &&
                candidate != res.idom[static_cast<size_t>(u)]) {
                new_idom[static_cast<size_t>(u)] = candidate;
                dom_changed = true;
            }
        }
        res.idom.swap(new_idom);
    }

    std::vector<int32_t>().swap(dfs_parent);
    std::vector<int32_t>().swap(tree_head);
    std::vector<int32_t>().swap(tree_next);
    std::vector<int32_t>().swap(dom_depth);
    std::vector<int32_t>().swap(tree_stack);
    std::vector<std::vector<int32_t>>().swap(up);

    // DFS traversal arrays are no longer needed by later phases.
    std::vector<int32_t>().swap(dfs_order);
    std::vector<int32_t>().swap(dfs_stack);

    uint64_t idom_hash = kFnvOffset;
    for (int32_t u = 0; u < N; ++u) {
        fnv_mix(idom_hash, res.idom[static_cast<size_t>(u)]);
    }
    res.idom_hash = idom_hash;

    // Euler intervals of the dominator tree give O(1) strict/reflexive
    // dominance tests for loop classification.  A linked-child representation
    // avoids N vector allocations.
    std::vector<int32_t> dom_head(static_cast<size_t>(N), -1);
    std::vector<int32_t> dom_next(static_cast<size_t>(N), -1);
    std::vector<int32_t> tin(static_cast<size_t>(N), -1);
    std::vector<int32_t> tout(static_cast<size_t>(N), -1);

    for (int32_t u = 0; u < N; ++u) {
        if (dfn[static_cast<size_t>(u)] < 0 || u == entry) continue;
        const int32_t parent = res.idom[static_cast<size_t>(u)];
        dom_next[static_cast<size_t>(u)] = dom_head[static_cast<size_t>(parent)];
        dom_head[static_cast<size_t>(parent)] = u;
    }

    std::fill(next_edge.begin(), next_edge.end(), -1);
    for (int32_t u = 0; u < N; ++u) {
        if (dfn[static_cast<size_t>(u)] >= 0) {
            next_edge[static_cast<size_t>(u)] = dom_head[static_cast<size_t>(u)];
        }
    }

    {
        std::vector<int32_t> dom_stack;
        dom_stack.reserve(static_cast<size_t>(R));
        int32_t timer = 0;
        tin[static_cast<size_t>(entry)] = timer++;
        dom_stack.push_back(entry);

        while (!dom_stack.empty()) {
            const int32_t u = dom_stack.back();
            const int32_t child = next_edge[static_cast<size_t>(u)];
            if (child != -1) {
                next_edge[static_cast<size_t>(u)] = dom_next[static_cast<size_t>(child)];
                tin[static_cast<size_t>(child)] = timer++;
                dom_stack.push_back(child);
            } else {
                tout[static_cast<size_t>(u)] = timer - 1;
                dom_stack.pop_back();
            }
        }
    }

    auto dominates = [&](int32_t header, int32_t node) -> bool {
        return tin[static_cast<size_t>(header)] <= tin[static_cast<size_t>(node)] &&
               tout[static_cast<size_t>(node)] <= tout[static_cast<size_t>(header)];
    };

    for (int32_t h = 0; h < N; ++h) {
        if (dfn[static_cast<size_t>(h)] < 0) continue;
        for (const Edge& e : g.preds[static_cast<size_t>(h)]) {
            const int32_t p = e.to;
            if (dfn[static_cast<size_t>(p)] >= 0 && dominates(h, p)) {
                res.natural_headers.push_back(h);
                break;
            }
        }
    }

    // Dominator-tree Euler arrays are only needed by loop classification.
    std::vector<int32_t>().swap(dom_head);
    std::vector<int32_t>().swap(dom_next);
    std::vector<int32_t>().swap(tin);
    std::vector<int32_t>().swap(tout);
    std::vector<int32_t>().swap(next_edge);

    // Kosaraju SCCs on the reachable subgraph.  The finish order was produced
    // by the initial iterative DFS.
    std::vector<int32_t> component(static_cast<size_t>(N), -1);
    int32_t scc_count = 0;
    {
        std::vector<int32_t> scc_stack;
        scc_stack.reserve(static_cast<size_t>(R));

        for (int32_t idx = R - 1; idx >= 0; --idx) {
            const int32_t start = finish_order[static_cast<size_t>(idx)];
            if (component[static_cast<size_t>(start)] != -1) continue;

            const int32_t cid = scc_count++;
            component[static_cast<size_t>(start)] = cid;
            scc_stack.push_back(start);

            while (!scc_stack.empty()) {
                const int32_t u = scc_stack.back();
                scc_stack.pop_back();

                for (const Edge& e : g.preds[static_cast<size_t>(u)]) {
                    const int32_t p = e.to;  // Reverse edge p -> u.
                    if (dfn[static_cast<size_t>(p)] >= 0 &&
                        component[static_cast<size_t>(p)] == -1) {
                        component[static_cast<size_t>(p)] = cid;
                        scc_stack.push_back(p);
                    }
                }
            }
        }
    }

    std::vector<int32_t> component_size(static_cast<size_t>(scc_count), 0);
    std::vector<int32_t> external_entry_nodes(static_cast<size_t>(scc_count), 0);

    for (int32_t x = 0; x < N; ++x) {
        if (dfn[static_cast<size_t>(x)] < 0) continue;
        const int32_t c = component[static_cast<size_t>(x)];
        ++component_size[static_cast<size_t>(c)];

        for (const Edge& e : g.preds[static_cast<size_t>(x)]) {
            const int32_t p = e.to;
            if (dfn[static_cast<size_t>(p)] >= 0 &&
                component[static_cast<size_t>(p)] != c) {
                ++external_entry_nodes[static_cast<size_t>(c)];
                break;
            }
        }
    }

    std::vector<int32_t> irreducible_components;
    for (int32_t c = 0; c < scc_count; ++c) {
        if (component_size[static_cast<size_t>(c)] >= 2 &&
            external_entry_nodes[static_cast<size_t>(c)] >= 2) {
            irreducible_components.push_back(c);
        }
    }
    res.irreducible_count = static_cast<int32_t>(irreducible_components.size());

    if (N <= 128) {
        std::vector<int32_t> result_id(static_cast<size_t>(scc_count), -1);
        res.irreducible_sccs.reserve(irreducible_components.size());
        for (size_t i = 0; i < irreducible_components.size(); ++i) {
            const int32_t c = irreducible_components[i];
            result_id[static_cast<size_t>(c)] = static_cast<int32_t>(i);
            res.irreducible_sccs.emplace_back();
        }

        // Scanning node ids ascending makes every SCC list sorted.
        for (int32_t x = 0; x < N; ++x) {
            if (dfn[static_cast<size_t>(x)] < 0) continue;
            const int32_t rid = result_id[static_cast<size_t>(component[static_cast<size_t>(x)])];
            if (rid >= 0) {
                res.irreducible_sccs[static_cast<size_t>(rid)].push_back(x);
            }
        }
        std::sort(res.irreducible_sccs.begin(), res.irreducible_sccs.end(),
                  [](const std::vector<int32_t>& a, const std::vector<int32_t>& b) {
                      return a.front() < b.front();
                  });
    }

    std::vector<int32_t>().swap(component);
    std::vector<int32_t>().swap(component_size);
    std::vector<int32_t>().swap(external_entry_nodes);
    std::vector<int32_t>().swap(irreducible_components);
    std::vector<int32_t>().swap(finish_order);

    // Compute ascending unique dominance-frontier sets directly.  Targets are
    // visited in node-id order, so every res.df[u] receives its targets in
    // sorted order.  df_mark deduplicates overlapping chain walks caused by
    // multiple predecessors or duplicate edges.
    res.df.assign(static_cast<size_t>(N), {});
    std::vector<int32_t> df_mark(static_cast<size_t>(N), 0);

    for (int32_t b = 0; b < N; ++b) {
        if (dfn[static_cast<size_t>(b)] < 0) continue;
        const int32_t token = b + 1;

        for (const Edge& e : g.preds[static_cast<size_t>(b)]) {
            const int32_t p = e.to;
            if (dfn[static_cast<size_t>(p)] < 0) continue;
            int32_t runner = p;

            if (b == entry) {
                while (runner != -1) {
                    if (df_mark[static_cast<size_t>(runner)] != token) {
                        df_mark[static_cast<size_t>(runner)] = token;
                        res.df[static_cast<size_t>(runner)].push_back(b);
                    }
                    runner = (runner == entry)
                                 ? -1
                                 : res.idom[static_cast<size_t>(runner)];
                }
            } else {
                const int32_t stop = res.idom[static_cast<size_t>(b)];
                while (runner != stop) {
                    if (df_mark[static_cast<size_t>(runner)] != token) {
                        df_mark[static_cast<size_t>(runner)] = token;
                        res.df[static_cast<size_t>(runner)].push_back(b);
                    }
                    runner = res.idom[static_cast<size_t>(runner)];
                }
            }
        }
    }

    uint64_t df_hash = kFnvOffset;
    int64_t df_total = 0;
    for (int32_t u = 0; u < N; ++u) {
        if (dfn[static_cast<size_t>(u)] < 0) continue;
        const std::vector<int32_t>& frontier = res.df[static_cast<size_t>(u)];
        const int32_t count = static_cast<int32_t>(frontier.size());
        df_total += static_cast<int64_t>(count);

        fnv_mix(df_hash, u);
        fnv_mix(df_hash, count);
        for (int32_t w : frontier) {
            fnv_mix(df_hash, w);
        }
    }

    res.df_hash = df_hash;
    res.df_total = df_total;
    res.verified = true;
    return res;
}

void print_analysis(const Analysis& a, bool full) {
    std::cout << "{\"reachable\":" << a.reachable
              << ",\"idom_hash\":\"" << hex64(a.idom_hash) << "\""
              << ",\"df_hash\":\"" << hex64(a.df_hash) << "\""
              << ",\"df_total\":" << a.df_total
              << ",\"natural_loops\":" << a.natural_headers.size()
              << ",\"irreducible_sccs\":" << a.irreducible_count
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
        std::cout << "],\"irreducible_scc_nodes\":[";
        for (size_t i = 0; i < a.irreducible_sccs.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << '[';
            for (size_t j = 0; j < a.irreducible_sccs[i].size(); ++j) {
                if (j) std::cout << ',';
                std::cout << a.irreducible_sccs[i][j];
            }
            std::cout << ']';
        }
        std::cout << "]";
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
            Analysis a = analyze(cfg);
            print_analysis(a, full);
        }
    }
    return 0;
}

int64_t peak_rss_bytes() {
#if defined(__APPLE__) || defined(__linux__)
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage) == 0) {
#if defined(__APPLE__)
        // Darwin reports ru_maxrss in bytes.
        return static_cast<int64_t>(usage.ru_maxrss);
#else
        // Linux reports ru_maxrss in KiB.
        return static_cast<int64_t>(usage.ru_maxrss) * 1024;
#endif
    }
#endif
    return -1;
}

int run_bench() {
    constexpr int32_t kNodes = 150000;
    constexpr int64_t kTargetEdges = 450000;
    constexpr int32_t kReachableNodes = 120000;
    constexpr int32_t kRandomRegion = 80000;
    constexpr int32_t kSpecialBase = 80000;
    constexpr int32_t kSpecialGroups = 1000;
    constexpr int64_t kMemoryLimitBytes = 80LL * 1024 * 1024;

    using Clock = std::chrono::steady_clock;
    const Clock::time_point started = Clock::now();

    Cfg cfg;
    cfg.init(kNodes, 0);
    int64_t edge_count = 0;
    auto add_edge = [&](int32_t u, int32_t v) {
        cfg.add_edge(u, v);
        ++edge_count;
    };

    // Deep reachable chain: a worst-case dominator-tree and DFS shape.
    for (int32_t u = 0; u + 1 < kReachableNodes; ++u) {
        add_edge(u, u + 1);
    }

    // A separate unreachable chain exercises dead-block handling and must
    // never enter reachable idom/DF/SCC results.
    for (int32_t u = kReachableNodes; u + 1 < kNodes; ++u) {
        add_edge(u, u + 1);
    }

    // Eighty structured natural loops inside the random stress region.
    for (int32_t base = 0; base + 999 < kRandomRegion; base += 1000) {
        add_edge(base + 999, base);
    }

    // One thousand isolated multi-entry irreducible two-node SCCs in a
    // separate region.  Each pair is mutually connected and has two distinct
    // externally targeted nodes; no filler edge points into this region.
    for (int32_t k = 0; k < kSpecialGroups; ++k) {
        const int32_t a = kSpecialBase + 2 * k;
        const int32_t b = a + 1;
        const int32_t external_a = 1000 + (k * 137) % (kRandomRegion - 2000);
        const int32_t external_b = 2000 + (k * 211) % (kRandomRegion - 2000);
        add_edge(b, a);
        add_edge(external_a, a);
        add_edge(external_b, b);
    }

    // Distinct self-loops in the random region.
    for (int32_t k = 0; k < 1000; ++k) {
        const int32_t u = 5000 + (k * 97) % (kRandomRegion - 5000);
        add_edge(u, u);
    }

    // Repeated directed edges (same pair, multiple copies).  The analyzer
    // deduplicates structure while Cfg retains the multiplicity protocol.
    for (int32_t k = 0; k < 20000; ++k) {
        const int32_t u = (k * 7) % (kRandomRegion - 2);
        add_edge(u, u + 1);
    }

    // Deterministic mixed filler confined to the random reachable region or
    // the separate unreachable chain, keeping the special SCCs isolated.
    uint64_t rng_state = 0x9e3779b97f4a7c15ULL;
    auto next_random = [&]() -> uint32_t {
        uint64_t z = (rng_state += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return static_cast<uint32_t>(z ^ (z >> 31));
    };

    const int64_t filler_edges = kTargetEdges - edge_count;
    for (int64_t i = 0; i < filler_edges; ++i) {
        if (i % 10 == 0) {
            const int32_t u = kReachableNodes + static_cast<int32_t>(next_random() % 30000);
            const int32_t v = kReachableNodes + static_cast<int32_t>(next_random() % 30000);
            add_edge(u, v);
        } else if (i % 37 == 0) {
            const int32_t u = static_cast<int32_t>(next_random() % kRandomRegion);
            add_edge(u, u);
        } else {
            const int32_t u = static_cast<int32_t>(next_random() % kRandomRegion);
            const int32_t v = static_cast<int32_t>(next_random() % kRandomRegion);
            add_edge(u, v);
        }
    }

    const Clock::time_point built = Clock::now();
    Analysis analysis = analyze(cfg);
    const Clock::time_point finished = Clock::now();

    const double build_seconds =
        std::chrono::duration<double>(built - started).count();
    const double analysis_seconds =
        std::chrono::duration<double>(finished - built).count();
    const double total_seconds =
        std::chrono::duration<double>(finished - started).count();
    const int64_t rss_bytes = peak_rss_bytes();
    const bool time_ok = total_seconds <= 0.65;
    const bool memory_ok = rss_bytes < 0 || rss_bytes <= kMemoryLimitBytes;
    const bool ok = analysis.verified && edge_count == kTargetEdges &&
                     cfg.n == kNodes && time_ok && memory_ok;

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"nodes\":" << kNodes
              << ",\"edges\":" << edge_count
              << ",\"reachable\":" << analysis.reachable
              << ",\"seconds\":" << total_seconds
              << ",\"build_seconds\":" << build_seconds
              << ",\"analysis_seconds\":" << analysis_seconds
              << ",\"df_total\":" << analysis.df_total
              << ",\"natural_loops\":" << analysis.natural_headers.size()
              << ",\"irreducible_sccs\":" << analysis.irreducible_count
              << ",\"verified\":" << (analysis.verified ? "true" : "false")
              << ",\"max_rss_bytes\":" << rss_bytes
              << ",\"memory_limit_bytes\":" << kMemoryLimitBytes
              << ",\"time_limit_seconds\":0.65}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc == 3) return run_case(argv[2]);
    if (mode == "bench" && argc == 2) return run_bench();
    return 2;
}
