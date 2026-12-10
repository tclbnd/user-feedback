#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <queue>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <vector>

namespace {

using i64 = int64_t;
using i128 = __int128_t;

// Large enough to dominate every possible path cost (n * 2^63) without
// colliding with real distances and without overflowing __int128.
const i128 COST_INF = (i128(1) << 120);

struct InputEdge {
    int u, v;
    i64 cap, cost;
};

// Residual arcs live in flat parallel arrays; arcs 2*i and 2*i+1 are reverse
// partners of input edge i, so an augmenting path only needs arc indices.
struct HeapItem {
    i128 dist;
    int node;
    bool operator<(const HeapItem& other) const { return dist > other.dist; }
};

struct SolveResult {
    bool ok = true;
    bool negative_cycle = false;
    bool invalid = false;
    i128 flow = 0;
    i128 cost = 0;
    uint64_t augmentations = 0;
    bool conserved = true;
    bool optimal = true;
};

std::string i128_str(i128 value) {
    if (value == 0) return "0";
    bool negative = value < 0;
    if (negative) value = -value;
    std::string digits;
    while (value > 0) {
        digits.push_back(static_cast<char>('0' + static_cast<int>(value % 10)));
        value /= 10;
    }
    if (negative) digits.push_back('-');
    std::reverse(digits.begin(), digits.end());
    return digits;
}

int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

bool parse_i64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    errno = 0;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (!end || *end != '\0' || errno == ERANGE) return false;
    out = static_cast<int64_t>(v);
    return true;
}

bool parse_int(const std::string& s, int& out) {
    int64_t v = 0;
    if (!parse_i64(s, v)) return false;
    if (v < std::numeric_limits<int>::min() || v > std::numeric_limits<int>::max()) return false;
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

// Successive-shortest-path min-cost flow on a CSR-like residual graph.
// Potentials are seeded by a super-source Bellman-Ford/SPFA pass that also
// proves the absence of a negative cycle. Once seeded, every Dijkstra pass
// only sees non-negative reduced costs, so the algorithm terminates.
class Solver {
public:
    Solver(int n, const std::vector<InputEdge>& edges)
        : n_(n), head_(n, -1), arc_from_(), arc_to_(), arc_next_(), arc_cap_(), orig_cap_(), arc_cost_(),
          pot_(n), dist_(n), prev_arc_(n), level_(n), iter_(n), bfs_queue_(), path_(),
          arc_count_(0) {
        const int max_arcs = 2 * static_cast<int>(edges.size());
        arc_from_.reserve(max_arcs);
        arc_to_.reserve(max_arcs);
        arc_next_.reserve(max_arcs);
        arc_cap_.reserve(max_arcs);
        orig_cap_.reserve(max_arcs);
        arc_cost_.reserve(max_arcs);
        for (int i = 0; i < static_cast<int>(edges.size()); ++i) {
            const InputEdge& e = edges[i];
            addArc(e.u, e.v, e.cap, i128(e.cost));
            addArc(e.v, e.u, 0, -i128(e.cost));
        }
    }

    SolveResult solve(int s, int t, i64 limit) {
        SolveResult res;
        if (limit < -1) {
            res.ok = false;
            res.invalid = true;
            return res;
        }
        if (!seedPotentials()) {
            res.ok = false;
            res.negative_cycle = true;
            return res;
        }
        if (s == t) {
            res.flow = 0;
            res.cost = 0;
            res.optimal = checkOptimality();
            return res;
        }
        i128 target = (limit < 0) ? COST_INF : i128(limit);
        while (res.flow < target) {
            if (!dijkstra(s, t)) break;
            // Every admissible (zero reduced-cost) s-t path is a shortest path,
            // so push a blocking flow in one Dijkstra phase instead of a single
            // path. Cost per unit stays pot[t]-pot[s] for the whole phase.
            i128 unit_cost = pot_[t] - pot_[s];
            while (res.flow < target) {
                if (!buildLevels(s, t)) break;
                iter_ = head_;
                i128 sent;
                while (res.flow < target && (sent = augmentInLevelGraph(s, t, target - res.flow)) > 0) {
                    res.flow += sent;
                    res.cost += sent * unit_cost;
                    ++res.augmentations;
                }
            }
        }
        res.conserved = checkConservation(s, t, res.flow);
        res.optimal = checkOptimality();
        return res;
    }

private:
    bool admissible(int a) const {
        return arc_cost_[a] + pot_[arc_from_[a]] - pot_[arc_to_[a]] == 0;
    }

    // Dinic-style level graph over residual arcs with zero reduced cost.
    bool buildLevels(int s, int t) {
        std::fill(level_.begin(), level_.end(), -1);
        level_[s] = 0;
        bfs_queue_.clear();
        bfs_queue_.push_back(s);
        size_t qh = 0;
        while (qh < bfs_queue_.size()) {
            int u = bfs_queue_[qh++];
            for (int a = head_[u]; a != -1; a = arc_next_[a]) {
                if (arc_cap_[a] <= 0) continue;
                int v = arc_to_[a];
                if (level_[v] >= 0 || !admissible(a)) continue;
                level_[v] = level_[u] + 1;
                bfs_queue_.push_back(v);
            }
        }
        return level_[t] >= 0;
    }

    // Find and saturate one s-t path in the zero-reduced-cost level graph.
    // Iterative on purpose: paths can be thousands of hops deep and a
    // recursive Dinic DFS would overflow the stack on large topologies.
    i128 augmentInLevelGraph(int s, int t, i128 limit) {
        path_.clear();
        int u = s;
        while (true) {
            if (u == t) {
                i128 add = limit;
                for (int a : path_) {
                    if (arc_cap_[a] < add) add = i128(arc_cap_[a]);
                }
                for (int a : path_) {
                    arc_cap_[a] -= add;
                    arc_cap_[a ^ 1] += add;
                }
                return add;
            }
            int a = iter_[u];
            while (a != -1) {
                if (arc_cap_[a] > 0) {
                    int v = arc_to_[a];
                    if (level_[v] == level_[u] + 1 && admissible(a)) break;
                }
                a = arc_next_[a];
            }
            iter_[u] = a;
            if (a == -1) {
                level_[u] = -1;  // dead end; prune for this phase
                if (u == s) return 0;
                int pa = path_.back();
                path_.pop_back();
                u = arc_from_[pa];
                iter_[u] = arc_next_[pa];  // skip the exhausted arc
            } else {
                path_.push_back(a);
                u = arc_to_[a];
            }
        }
    }

    void addArc(int u, int v, i64 cap, i128 cost) {
        arc_from_.push_back(u);
        arc_to_.push_back(v);
        arc_next_.push_back(head_[u]);
        arc_cap_.push_back(cap);
        orig_cap_.push_back(cap);
        arc_cost_.push_back(cost);
        head_[u] = arc_count_++;
    }

    // SPFA from a virtual super source (dist 0 to every node). Any negative
    // cycle reachable that way makes the instance infeasible; bail out as
    // soon as one is proven instead of looping forever.
    bool seedPotentials() {
        std::fill(pot_.begin(), pot_.end(), i128(0));
        std::vector<int> depth(n_, 0);
        std::vector<int> queue;
        queue.reserve(static_cast<size_t>(n_) * 2);
        std::vector<char> in_queue(n_, 0);
        for (int v = 0; v < n_; ++v) {
            queue.push_back(v);
            in_queue[v] = 1;
        }
        size_t qh = 0;
        while (qh < queue.size()) {
            int u = queue[qh++];
            in_queue[u] = 0;
            if (qh > static_cast<size_t>(n_) * 4 && qh * 2 > queue.size()) {
                queue.erase(queue.begin(), queue.begin() + static_cast<long>(qh));
                qh = 0;
            }
            for (int a = head_[u]; a != -1; a = arc_next_[a]) {
                if (arc_cap_[a] <= 0) continue;
                int v = arc_to_[a];
                if (pot_[u] + arc_cost_[a] < pot_[v]) {
                    pot_[v] = pot_[u] + arc_cost_[a];
                    // A relaxation path of n edges revisits a vertex; since
                    // every step strictly lowered the label, that cycle is
                    // negative, so the instance is infeasible.
                    if ((depth[v] = depth[u] + 1) >= n_) return false;
                    if (!in_queue[v]) {
                        queue.push_back(v);
                        in_queue[v] = 1;
                    }
                }
            }
        }
        return true;
    }

    bool dijkstra(int s, int t) {
        std::fill(dist_.begin(), dist_.end(), COST_INF);
        std::fill(prev_arc_.begin(), prev_arc_.end(), -1);
        dist_[s] = 0;
        std::priority_queue<HeapItem> pq;
        pq.push({i128(0), s});
        while (!pq.empty()) {
            HeapItem top = pq.top();
            pq.pop();
            if (top.dist > dist_[top.node]) continue;
            int u = top.node;
            for (int a = head_[u]; a != -1; a = arc_next_[a]) {
                if (arc_cap_[a] <= 0) continue;
                int v = arc_to_[a];
                i128 nd = top.dist + arc_cost_[a] + pot_[u] - pot_[v];
                if (nd < dist_[v]) {
                    dist_[v] = nd;
                    prev_arc_[v] = a;
                    pq.push({nd, v});
                }
            }
        }
        if (dist_[t] >= COST_INF) return false;
        for (int v = 0; v < n_; ++v) {
            if (dist_[v] < COST_INF) pot_[v] += dist_[v];
        }
        return true;
    }

    // Verify flow conservation on the original-edge network: only s may
    // supply flow, only t may consume it, and the totals match.
    bool checkConservation(int s, int t, i128 flow) const {
        std::vector<i128> balance(n_, 0);
        for (size_t i = 0; i + 1 < orig_cap_.size(); i += 2) {
            int a = static_cast<int>(i);
            i128 used = orig_cap_[a] - arc_cap_[a];
            if (used == 0) continue;
            int u = arc_from_[a];
            int v = arc_to_[a];
            balance[u] -= used;
            balance[v] += used;
        }
        for (int v = 0; v < n_; ++v) {
            if (v == s || v == t) continue;
            if (balance[v] != 0) return false;
        }
        return balance[s] == -flow && balance[t] == flow;
    }

    // A flow is min-cost for its value iff the residual graph has no negative
    // cycle. Cycle weights are potential-invariant, so stale potentials on
    // unreachable nodes cannot produce false positives.
    bool checkOptimality() const {
        std::vector<i128> label(n_, 0);
        std::vector<int> depth(n_, 0);
        std::vector<char> in_queue(n_, 0);
        std::vector<int> queue;
        queue.reserve(static_cast<size_t>(n_) * 2);
        for (int v = 0; v < n_; ++v) {
            queue.push_back(v);
            in_queue[v] = 1;
        }
        size_t qh = 0;
        while (qh < queue.size()) {
            int u = queue[qh++];
            in_queue[u] = 0;
            if (qh > static_cast<size_t>(n_) * 4 && qh * 2 > queue.size()) {
                queue.erase(queue.begin(), queue.begin() + static_cast<long>(qh));
                qh = 0;
            }
            for (int a = head_[u]; a != -1; a = arc_next_[a]) {
                if (arc_cap_[a] <= 0) continue;
                int v = arc_to_[a];
                i128 reduced = arc_cost_[a] + pot_[u] - pot_[v];
                if (label[u] + reduced < label[v]) {
                    label[v] = label[u] + reduced;
                    if ((depth[v] = depth[u] + 1) >= n_) return false;
                    if (!in_queue[v]) {
                        queue.push_back(v);
                        in_queue[v] = 1;
                    }
                }
            }
        }
        return true;
    }

    int n_;
    std::vector<int> head_;
    std::vector<int> arc_from_;
    std::vector<int> arc_to_;
    std::vector<int> arc_next_;
    std::vector<i64> arc_cap_;
    std::vector<i64> orig_cap_;
    std::vector<i128> arc_cost_;
    std::vector<i128> pot_;
    std::vector<i128> dist_;
    std::vector<int> prev_arc_;
    std::vector<int> level_;
    std::vector<int> iter_;
    std::vector<int> bfs_queue_;
    std::vector<int> path_;
    int arc_count_;
};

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
            if (s < 0 || s >= n || t < 0 || t >= n) return print_invalid();
            Solver solver(n, edges);
            SolveResult r = solver.solve(s, t, lim);
            if (!r.ok) {
                if (r.invalid) return print_invalid();
                std::cout << "{\"op\":\"solve\",\"ok\":false,\"error\":\"NEGATIVE_CYCLE\"}\n";
            } else {
                std::cout << "{\"op\":\"solve\",\"ok\":true,\"flow\":" << i128_str(r.flow)
                          << ",\"cost\":" << i128_str(r.cost)
                          << ",\"augmentations\":" << r.augmentations
                          << ",\"conserved\":" << (r.conserved ? "true" : "false") << "}\n";
            }
        } else {
            return print_invalid();
        }
    }
    return 0;
}

// Deterministic xorshift generator for the benchmark graph.
struct Rng {
    uint64_t state;
    uint64_t next() {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        return state;
    }
    int range(int lo, int hi) {  // inclusive
        return lo + static_cast<int>(next() % static_cast<uint64_t>(hi - lo + 1));
    }
};

int run_bench() {
    using clock = std::chrono::steady_clock;
    const auto t0 = clock::now();

    const int kNodes = 5000;
    const int kEdges = 25000;
    const int kSource = 0;
    const int kSink = kNodes - 1;

    Rng rng{0x9E3779B97F4A7C15ULL};
    std::vector<InputEdge> edges;
    edges.reserve(kEdges + kNodes);
    // A single forward ring guarantees every node is reachable from the
    // source, which keeps the residual optimality sweep meaningful.
    for (int v = 0; v + 1 < kNodes; ++v) {
        edges.push_back({v, v + 1, rng.range(1000, 5000), i64(0)});
    }
    while (static_cast<int>(edges.size()) < kEdges) {
        int u = rng.range(0, kNodes - 1);
        int v = rng.range(0, kNodes - 1);
        if (u == v) continue;
        if (u > v) std::swap(u, v);  // keep the layered DAG acyclic
        i64 cost;
        int pick = rng.range(0, 99);
        if (pick < 4) {
            cost = -rng.range(1, 40);  // legitimate idle-rate subsidy arcs
        } else if (pick < 84) {
            cost = rng.range(-5, 60);
        } else {
            cost = rng.range(1, 400);
        }
        edges.push_back({u, v, rng.range(1, 3000), cost});
    }

    Solver solver(kNodes, edges);
    SolveResult r = solver.solve(kSource, kSink, -1);

    const auto t1 = clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    double rss_mib = 0.0;
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage) == 0) {
        rss_mib = static_cast<double>(usage.ru_maxrss) / (1024.0 * 1024.0);
    }

    bool ok = r.ok && r.conserved && r.optimal && seconds <= 0.55 && rss_mib <= 48.0;
    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"nodes\":" << kNodes
              << ",\"edges\":" << edges.size()
              << ",\"flow\":" << i128_str(r.flow)
              << ",\"cost\":" << i128_str(r.cost)
              << ",\"conserved\":" << (r.conserved ? "true" : "false")
              << ",\"optimal\":" << (r.optimal ? "true" : "false")
              << ",\"seconds\":" << std::fixed << std::setprecision(4) << seconds
              << ",\"rss_mib\":" << std::setprecision(2) << rss_mib;
    std::cout.unsetf(std::ios::floatfield);
    std::cout << "}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: mincostflow run <case.txt> | bench\n";
    return 2;
}
