// Link-Cut Tree dynamic forest path aggregation + online dynamic MST engine.
// All aggregate arithmetic uses signed 128-bit so that 64-bit node/edge
// weights never truncate or overflow on long paths or large totals.

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <queue>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <utility>
#include <vector>

namespace {

using i128 = __int128_t;
using u128 = __uint128_t;

// Neutral element for max: far below any int64_t value.
static constexpr i128 NEGINF = -((i128)1 << 120);

struct Node {
    int lc = 0, rc = 0, fa = 0;
    int sz = 1;             // number of represented nodes (path length)
    int cnt = 1;            // number of additive (non-neutral) nodes
    int mxe = 0;            // node carrying the current subtree maximum
    unsigned char rev = 0;
    unsigned char neutral = 0;  // max-only node (MST vertices): excluded from sum
    long long eid = -1;     // MST edge id (-1 for forest vertices / null)
    i128 val = 0;
    i128 sum = 0;
    i128 lazy = 0;
    i128 mx = NEGINF;
};

class LinkCutTree {
public:
    void init(int n) {
        nodes_.clear();
        nodes_.reserve(static_cast<size_t>(n) + 1);
        Node nil;
        nil.sz = 0;
        nil.cnt = 0;
        nil.mx = NEGINF;
        nodes_.push_back(nil);  // index 0 = null sentinel
        for (int i = 1; i <= n; ++i) {
            Node z;
            z.mxe = i;
            z.mx = 0;  // initial vertex weight is 0
            nodes_.push_back(z);
        }
        stk_.clear();
        stk_.reserve(static_cast<size_t>(n) + 1);
    }

    int addNode(i128 w, long long eid) {
        Node z;
        int id = static_cast<int>(nodes_.size());
        z.mxe = id;
        z.val = z.sum = z.mx = w;
        z.eid = eid;
        nodes_.push_back(z);
        return id;
    }

    // Pre-allocate room for future edge nodes so growth never reallocates.
    void reserveExtra(size_t extra) { nodes_.reserve(nodes_.size() + extra); }

    size_t size() const { return nodes_.size(); }
    int subtreeSize(int x) const { return nodes_[x].sz; }
    i128 subtreeSum(int x) const { return nodes_[x].sum; }
    i128 subtreeMax(int x) const { return nodes_[x].mx; }
    int subtreeMaxNode(int x) const { return nodes_[x].mxe; }
    long long edgeEid(int x) const { return nodes_[x].eid; }
    void markNeutralVertex(int x) {
        Node& t = nodes_[x];
        t.neutral = 1;
        t.cnt = 0;
        t.val = t.mx = NEGINF;
        t.sum = 0;
        t.mxe = x;
    }

    bool isRoot(int x) const {
        int f = nodes_[x].fa;
        return nodes_[f].lc != x && nodes_[f].rc != x;
    }

    void pushUp(int x) {
        Node& t = nodes_[x];
        int l = t.lc, r = t.rc;
        t.sz = 1 + nodes_[l].sz + nodes_[r].sz;
        t.cnt = (t.neutral ? 0 : 1) + nodes_[l].cnt + nodes_[r].cnt;
        // Neutral (MST vertex) nodes carry only a max identity and must never
        // contribute to additive aggregates, otherwise their NEGINF weights
        // would overflow on long splay subtrees.
        i128 self = t.neutral ? 0 : t.val;
        t.sum = self + nodes_[l].sum + nodes_[r].sum;
        t.mx = t.val;
        t.mxe = x;
        if (nodes_[l].mx > t.mx) { t.mx = nodes_[l].mx; t.mxe = nodes_[l].mxe; }
        if (nodes_[r].mx > t.mx) { t.mx = nodes_[r].mx; t.mxe = nodes_[r].mxe; }
    }

    void applyAdd(int x, i128 d) {
        if (x == 0) return;
        Node& t = nodes_[x];
        if (!t.neutral) t.val += d;
        t.sum += d * t.cnt;
        t.mx += d;
        t.lazy += d;
    }

    void applyRev(int x) {
        if (x == 0) return;
        Node& t = nodes_[x];
        std::swap(t.lc, t.rc);
        t.rev ^= 1;
    }

    void pushDown(int x) {
        Node& t = nodes_[x];
        if (t.rev) {
            applyRev(t.lc);
            applyRev(t.rc);
            t.rev = 0;
        }
        if (t.lazy != 0) {
            applyAdd(t.lc, t.lazy);
            applyAdd(t.rc, t.lazy);
            t.lazy = 0;
        }
    }

    void pushAll(int x) {
        stk_.clear();
        int y = x;
        stk_.push_back(y);
        while (!isRoot(y)) { y = nodes_[y].fa; stk_.push_back(y); }
        for (auto it = stk_.rbegin(); it != stk_.rend(); ++it) pushDown(*it);
    }

    void rotate(int x) {
        int y = nodes_[x].fa, z = nodes_[y].fa;
        int dir = (nodes_[y].rc == x);  // 0 = left child, 1 = right child
        int b = dir ? nodes_[x].lc : nodes_[x].rc;
        if (!isRoot(y)) {
            if (nodes_[z].lc == y) nodes_[z].lc = x;
            else nodes_[z].rc = x;
        }
        nodes_[x].fa = z;
        if (dir == 0) {
            nodes_[y].lc = b;
            if (b) nodes_[b].fa = y;
            nodes_[x].rc = y;
        } else {
            nodes_[y].rc = b;
            if (b) nodes_[b].fa = y;
            nodes_[x].lc = y;
        }
        nodes_[y].fa = x;
        pushUp(y);
        pushUp(x);
    }

    void splay(int x) {
        pushAll(x);
        while (!isRoot(x)) {
            int y = nodes_[x].fa, z = nodes_[y].fa;
            if (!isRoot(y)) {
                bool zigzig = (nodes_[y].lc == x) == (nodes_[z].lc == y);
                rotate(zigzig ? y : x);
            }
            rotate(x);
        }
    }

    void access(int x) {
        int last = 0;
        for (int y = x; y != 0; y = nodes_[y].fa) {
            splay(y);
            nodes_[y].rc = last;
            pushUp(y);
            last = y;
        }
        splay(x);
    }

    void makeRoot(int x) {
        access(x);
        applyRev(x);
    }

    int findRoot(int x) {
        access(x);
        while (nodes_[x].lc != 0) { pushDown(x); x = nodes_[x].lc; }
        splay(x);
        return x;
    }

    bool connected(int x, int y) { return findRoot(x) == findRoot(y); }

    bool link(int x, int y) {
        if (x == y) return false;
        makeRoot(x);
        if (findRoot(y) == x) return false;  // already in one tree
        nodes_[x].fa = y;
        return true;
    }

    // Succeeds only when (x, y) is a direct edge of the represented forest.
    bool cut(int x, int y) {
        if (x == y) return false;
        makeRoot(x);
        access(y);
        Node& t = nodes_[y];
        if (t.lc == x && nodes_[x].rc == 0) {
            t.lc = 0;
            nodes_[x].fa = 0;
            pushUp(y);
            return true;
        }
        return false;
    }

    void setVal(int x, i128 w) {
        access(x);
        nodes_[x].val = w;
        pushUp(x);
    }

    bool pathAdd(int x, int y, i128 d) {
        if (findRoot(x) != findRoot(y)) return false;
        makeRoot(x);
        access(y);
        applyAdd(y, d);
        return true;
    }

    bool pathSum(int x, int y, i128& out_sum, int& out_len) {
        if (findRoot(x) != findRoot(y)) return false;
        makeRoot(x);
        access(y);
        out_sum = nodes_[y].sum;
        out_len = nodes_[y].sz;
        return true;
    }

    bool pathMax(int x, int y, i128& out_max, int& out_len) {
        if (findRoot(x) != findRoot(y)) return false;
        makeRoot(x);
        access(y);
        out_max = nodes_[y].mx;
        out_len = nodes_[y].sz;
        return true;
    }

    // Expose the x..y path so subtreeMax / subtreeMaxNode on y describe it.
    bool exposePath(int x, int y) {
        if (findRoot(x) != findRoot(y)) return false;
        makeRoot(x);
        access(y);
        return true;
    }

private:
    std::vector<Node> nodes_;
    std::vector<int> stk_;
};

struct DSU {
    std::vector<int> parent, siz;
    void init(int n) {
        parent.resize(static_cast<size_t>(n) + 1);
        siz.assign(static_cast<size_t>(n) + 1, 1);
        for (int i = 0; i <= n; ++i) parent[i] = i;
    }
    int find(int x) {
        int r = x;
        while (parent[r] != r) r = parent[r];
        while (parent[x] != x) { int nxt = parent[x]; parent[x] = r; x = nxt; }
        return r;
    }
    bool unite(int a, int b) {
        a = find(a);
        b = find(b);
        if (a == b) return false;
        if (siz[a] < siz[b]) std::swap(a, b);
        parent[b] = a;
        siz[a] += siz[b];
        return true;
    }
};

// Online incremental MST: every graph edge is an LCT edge node linked between
// its endpoint vertices. Vertex nodes carry NEGINF so path maxima always
// resolve to an actual edge.
class MstEngine {
public:
    void init(int n, size_t edge_capacity_hint = 0) {
        n_ = n;
        components_ = n;
        edge_count_ = 0;
        total_ = 0;
        tree_.init(n);
        tree_.reserveExtra(edge_capacity_hint);
        for (int i = 1; i <= n; ++i) tree_.markNeutralVertex(i);
        eu_.assign(static_cast<size_t>(n) + 1, 0);
        ev_.assign(static_cast<size_t>(n) + 1, 0);
        eu_.reserve(static_cast<size_t>(n) + 1 + edge_capacity_hint);
        ev_.reserve(static_cast<size_t>(n) + 1 + edge_capacity_hint);
        dsu_.init(n);
    }

    // Returns accepted; replaced receives the replaced edge id (-1 if none).
    bool add(long long eid, int u, int v, long long w, long long& replaced) {
        replaced = -1;
        if (u == v || u < 1 || v < 1 || u > n_ || v > n_) return false;
        int ru = dsu_.find(u);
        int rv = dsu_.find(v);
        int en = tree_.addNode(static_cast<i128>(w), eid);
        eu_.push_back(u);
        ev_.push_back(v);

        if (ru != rv) {
            dsu_.unite(ru, rv);
            tree_.link(u, en);
            tree_.link(en, v);
            --components_;
            ++edge_count_;
            total_ += w;
            return true;
        }

        // Same component: replace only if strictly lighter than the path max.
        if (!tree_.exposePath(u, v)) return false;  // defensive, unreachable
        i128 path_max = tree_.subtreeMax(v);
        int old_node = tree_.subtreeMaxNode(v);
        if (static_cast<i128>(w) < path_max) {
            int a = eu_[static_cast<size_t>(old_node)];
            int b = ev_[static_cast<size_t>(old_node)];
            replaced = tree_.edgeEid(old_node);
            tree_.cut(old_node, a);
            tree_.cut(old_node, b);
            tree_.link(u, en);
            tree_.link(en, v);
            total_ += static_cast<i128>(w) - path_max;
            return true;
        }
        return false;
    }

    int components() const { return components_; }
    int edgeCount() const { return edge_count_; }
    i128 totalWeight() const { return total_; }

private:
    LinkCutTree tree_;
    DSU dsu_;
    std::vector<int> eu_, ev_;
    int n_ = 0;
    int components_ = 0;
    int edge_count_ = 0;
    i128 total_ = 0;
};

// ----------------------------- output helpers -----------------------------

void appendI128(std::string& out, i128 v) {
    if (v == 0) { out.push_back('0'); return; }
    bool neg = v < 0;
    u128 a = neg ? static_cast<u128>(-(v + 1)) + 1u : static_cast<u128>(v);
    char buf[42];
    int k = 0;
    while (a != 0) { buf[k++] = static_cast<char>('0' + a % 10); a /= 10; }
    if (neg) out.push_back('-');
    while (k > 0) out.push_back(buf[--k]);
}

// --------------------------------- script ---------------------------------

int runScript(const std::string& path) {
    std::ifstream in(path);
    if (!in) return 1;
    LinkCutTree forest;
    MstEngine mst;
    std::string out;
    out.reserve(1u << 16);
    std::string line;
    while (std::getline(in, line)) {
        auto hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;

        if (cmd == "INIT") {
            int n = 1;
            iss >> n;
            forest.init(n);
        } else if (cmd == "SET_VAL") {
            int u = 1;
            long long w = 0;
            iss >> u >> w;
            forest.setVal(u, static_cast<i128>(w));
        } else if (cmd == "LINK") {
            int u = 0, v = 0;
            iss >> u >> v;
            bool ok = forest.link(u, v);
            out += "{\"op\":\"link\",\"u\":";
            out += std::to_string(u);
            out += ",\"v\":";
            out += std::to_string(v);
            out += ok ? ",\"ok\":true}\n" : ",\"ok\":false}\n";
        } else if (cmd == "CUT") {
            int u = 0, v = 0;
            iss >> u >> v;
            bool ok = forest.cut(u, v);
            out += "{\"op\":\"cut\",\"u\":";
            out += std::to_string(u);
            out += ",\"v\":";
            out += std::to_string(v);
            out += ok ? ",\"ok\":true}\n" : ",\"ok\":false}\n";
        } else if (cmd == "CONNECTED") {
            int u = 0, v = 0;
            iss >> u >> v;
            bool ok = forest.connected(u, v);
            out += "{\"op\":\"connected\",\"u\":";
            out += std::to_string(u);
            out += ",\"v\":";
            out += std::to_string(v);
            out += ok ? ",\"connected\":true}\n" : ",\"connected\":false}\n";
        } else if (cmd == "PATH_ADD") {
            int u = 0, v = 0;
            long long d = 0;
            iss >> u >> v >> d;
            bool ok = forest.pathAdd(u, v, static_cast<i128>(d));
            out += "{\"op\":\"path_add\",\"u\":";
            out += std::to_string(u);
            out += ",\"v\":";
            out += std::to_string(v);
            out += ok ? ",\"ok\":true}\n" : ",\"ok\":false}\n";
        } else if (cmd == "PATH_SUM" || cmd == "PATH_MAX") {
            int u = 0, v = 0;
            iss >> u >> v;
            i128 value = 0;
            int len = 0;
            bool ok = (cmd == "PATH_SUM") ? forest.pathSum(u, v, value, len)
                                          : forest.pathMax(u, v, value, len);
            out += "{\"op\":";
            out += (cmd == "PATH_SUM") ? "\"path_sum\"" : "\"path_max\"";
            out += ",\"u\":";
            out += std::to_string(u);
            out += ",\"v\":";
            out += std::to_string(v);
            if (!ok) {
                out += ",\"ok\":false,\"len\":0,\"value\":0}\n";
            } else {
                out += ",\"ok\":true,\"len\":";
                out += std::to_string(len);
                out += ",\"value\":";
                appendI128(out, value);
                out += "}\n";
            }
        } else if (cmd == "MST_INIT") {
            int n = 0;
            iss >> n;
            mst.init(n);
        } else if (cmd == "MST_ADD") {
            long long eid = 0, w = 0;
            int u = 0, v = 0;
            iss >> eid >> u >> v >> w;
            long long replaced = -1;
            bool accepted = mst.add(eid, u, v, w, replaced);
            out += "{\"op\":\"mst_add\",\"eid\":";
            out += std::to_string(eid);
            out += accepted ? ",\"accepted\":true,\"replaced_eid\":"
                            : ",\"accepted\":false,\"replaced_eid\":";
            out += std::to_string(replaced);
            out += ",\"mst_weight\":";
            appendI128(out, mst.totalWeight());
            out += "}\n";
        } else if (cmd == "MST_QUERY") {
            out += "{\"op\":\"mst_query\",\"components\":";
            out += std::to_string(mst.components());
            out += ",\"mst_edges\":";
            out += std::to_string(mst.edgeCount());
            out += ",\"mst_weight\":";
            appendI128(out, mst.totalWeight());
            out += "}\n";
        }
    }
    std::fwrite(out.data(), 1, out.size(), stdout);
    return 0;
}

// ---------------------------------- bench ----------------------------------

struct Rng {
    uint64_t state;
    explicit Rng(uint64_t seed) : state(seed) {}
    uint64_t next() {
        uint64_t z = (state += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    }
    int below(int n) { return static_cast<int>(next() % static_cast<uint64_t>(n)); }
    long long below64(long long n) {
        return static_cast<long long>(next() % static_cast<uint64_t>(n));
    }
};

struct Fnv64 {
    uint64_t h = 1469598103934665603ULL;
    void feed(const void* p, size_t n) {
        const auto* b = static_cast<const unsigned char*>(p);
        for (size_t i = 0; i < n; ++i) { h ^= b[i]; h *= 1099511628211ULL; }
    }
    void feed64(uint64_t v) { feed(&v, sizeof(v)); }
    void feedI128(i128 v) { feed64(static_cast<uint64_t>(static_cast<u128>(v))); }
};

struct KEdge { int u, v; long long w; };

// BFS connectivity on an adjacency-list reference forest.
bool refConnected(const std::vector<std::vector<int>>& adj,
                  std::vector<int>& mark, int& token, int s, int t,
                  std::vector<int>* parent_out = nullptr) {
    ++token;
    std::queue<int> q;
    q.push(s);
    mark[s] = token;
    if (parent_out) (*parent_out)[s] = 0;
    while (!q.empty()) {
        int x = q.front();
        q.pop();
        if (x == t) break;
        for (int y : adj[x]) {
            if (mark[y] == token) continue;
            mark[y] = token;
            if (parent_out) (*parent_out)[y] = x;
            q.push(y);
        }
    }
    return mark[t] == token;
}

int runBench() {
    const auto t_start = std::chrono::steady_clock::now();
    Rng rng(0x243f6a8885a308d3ULL);
    Fnv64 digest;
    int invariant_errors = 0;

    // ---------- Part A: 50k-node dynamic forest, 200k operations ----------
    const int kForestNodes = 50000;
    const int kForestOps = 200000;
    LinkCutTree forest;
    forest.init(kForestNodes);
    std::vector<std::vector<int>> adj(static_cast<size_t>(kForestNodes) + 1);
    std::vector<std::pair<int, int>> live_edges;
    live_edges.reserve(kForestNodes);
    std::vector<int> mark(static_cast<size_t>(kForestNodes) + 1, 0);
    std::vector<int> bfs_parent(static_cast<size_t>(kForestNodes) + 1, 0);
    int token = 0;

    for (int done = 0; done < kForestOps; ++done) {
        int mode = rng.below(100);
        if (mode < 32) {  // LINK
            int u = rng.below(kForestNodes) + 1;
            int v = rng.below(kForestNodes) + 1;
            bool ok = forest.link(u, v);
            bool expect = (u != v) && !refConnected(adj, mark, token, u, v);
            if (ok != expect) ++invariant_errors;
            if (ok) {
                adj[u].push_back(v);
                adj[v].push_back(u);
                live_edges.emplace_back(u, v);
            }
            digest.feed64(static_cast<uint64_t>(ok));
        } else if (mode < 50) {  // CUT, always drawn from real direct edges
            if (live_edges.empty()) {
                int u = rng.below(kForestNodes) + 1;
                digest.feed64(static_cast<uint64_t>(forest.connected(u, u)));
            } else {
                int idx = rng.below(static_cast<int>(live_edges.size()));
                int u = live_edges[idx].first, v = live_edges[idx].second;
                if (!forest.cut(u, v)) ++invariant_errors;
                if (forest.connected(u, v)) ++invariant_errors;
                auto erase_one = [](std::vector<int>& vec, int x) {
                    for (size_t i = 0; i < vec.size(); ++i)
                        if (vec[i] == x) { vec[i] = vec.back(); vec.pop_back(); return; }
                };
                erase_one(adj[u], v);
                erase_one(adj[v], u);
                live_edges[idx] = live_edges.back();
                live_edges.pop_back();
                digest.feed64(1);
            }
        } else if (mode < 65) {  // PATH_ADD
            int u = rng.below(kForestNodes) + 1;
            int v = rng.below(kForestNodes) + 1;
            long long d;
            if ((rng.next() & 15u) == 0) d = rng.below64(2000000001LL) - 1000000000LL;
            else d = static_cast<long long>(rng.below(2000001)) - 1000000;
            bool ok = forest.pathAdd(u, v, static_cast<i128>(d));
            digest.feed64(static_cast<uint64_t>(ok));
        } else if (mode < 80) {  // PATH_SUM
            int u = rng.below(kForestNodes) + 1;
            int v = rng.below(kForestNodes) + 1;
            i128 s = 0;
            int len = 0;
            bool ok = forest.pathSum(u, v, s, len);
            if (ok && len < 1) ++invariant_errors;
            digest.feed64(static_cast<uint64_t>(ok));
            digest.feed64(static_cast<uint64_t>(len));
            digest.feedI128(s);
        } else if (mode < 90) {  // PATH_MAX
            int u = rng.below(kForestNodes) + 1;
            int v = rng.below(kForestNodes) + 1;
            i128 m = 0;
            int len = 0;
            bool ok = forest.pathMax(u, v, m, len);
            if (ok && len < 1) ++invariant_errors;
            digest.feed64(static_cast<uint64_t>(ok));
            digest.feedI128(m);
        } else if (mode < 95) {  // CONNECTED
            int u = rng.below(kForestNodes) + 1;
            int v = rng.below(kForestNodes) + 1;
            bool got = forest.connected(u, v);
            bool expect = refConnected(adj, mark, token, u, v);
            if (got != expect) ++invariant_errors;
            digest.feed64(static_cast<uint64_t>(got));
        } else {  // SET_VAL with large 64-bit-range magnitudes
            int u = rng.below(kForestNodes) + 1;
            long long w;
            switch (rng.below(4)) {
                case 0: w = rng.below64(9000000000000000000LL); break;
                case 1: w = -rng.below64(9000000000000000000LL); break;
                default: w = static_cast<long long>(rng.below(2000001)) - 1000000;
            }
            forest.setVal(u, static_cast<i128>(w));
            digest.feed64(static_cast<uint64_t>(u));
            digest.feed64(static_cast<uint64_t>(w));
        }

        // Periodic large-scale BFS cross-checks, including indirect-cut rejection.
        if (done > 0 && done % 25000 == 0) {
            for (int probe = 0; probe < 4; ++probe) {
                int s = rng.below(kForestNodes) + 1;
                int t = rng.below(kForestNodes) + 1;
                bool expect = refConnected(adj, mark, token, s, t, &bfs_parent);
                bool got = forest.connected(s, t);
                if (expect != got) ++invariant_errors;
                if (expect) {
                    int far = t, depth = 0;
                    while (bfs_parent[far] != 0 && depth < 2) { far = bfs_parent[far]; ++depth; }
                    if (depth >= 2) {
                        if (forest.cut(s, far)) ++invariant_errors;  // not a direct edge
                        if (!forest.connected(s, far)) ++invariant_errors;
                    }
                }
            }
            size_t ref_edges = 0;
            for (int i = 1; i <= kForestNodes; ++i) ref_edges += adj[i].size();
            if (ref_edges != 2u * live_edges.size()) ++invariant_errors;
        }
    }

    // ---------- Part B: small forest exhaustively checked against BFS -------
    {
        const int kSmall = 240, kSmallOps = 30000;
        LinkCutTree small;
        small.init(kSmall);
        std::vector<std::vector<int>> radj(static_cast<size_t>(kSmall) + 1);
        std::vector<i128> rval(static_cast<size_t>(kSmall) + 1, 0);
        std::vector<int> par(static_cast<size_t>(kSmall) + 1, -1);
        for (int i = 1; i <= kSmall; ++i) {  // start from all-negative weights
            i128 w = -static_cast<i128>(1 + rng.below(1000));
            small.setVal(i, w);
            rval[i] = w;
        }
        for (int k = 0; k < kSmallOps; ++k) {
            int mode = rng.below(100);
            int u = rng.below(kSmall) + 1;
            int v = rng.below(kSmall) + 1;
            bool neg_phase = (k < 2500);  // weights stay strictly negative here

            if (mode < 30) {  // LINK
                bool expect = (u != v) &&
                              !refConnected(radj, mark, token, u, v);
                bool got = small.link(u, v);
                if (got != expect) ++invariant_errors;
                if (got) { radj[u].push_back(v); radj[v].push_back(u); }
            } else if (mode < 50) {  // CUT against arbitrary pairs
                bool expect = false;
                if (u != v)
                    for (int x : radj[u]) if (x == v) { expect = true; break; }
                bool got = small.cut(u, v);
                if (got != expect) ++invariant_errors;
                if (got) {
                    auto erase_one = [](std::vector<int>& vec, int x) {
                        for (size_t i = 0; i < vec.size(); ++i)
                            if (vec[i] == x) { vec[i] = vec.back(); vec.pop_back(); return; }
                    };
                    erase_one(radj[u], v);
                    erase_one(radj[v], u);
                }
            } else if (mode < 62) {  // PATH_ADD
                bool conn = refConnected(radj, mark, token, u, v, &par);
                i128 d;
                if (neg_phase) d = -static_cast<i128>(1 + rng.below(10000));
                else if ((rng.next() & 7u) == 0) d = static_cast<i128>(rng.below64(2000000001LL)) - 1000000000LL;
                else d = static_cast<i128>(rng.below(2000001)) - 1000000;
                bool got = small.pathAdd(u, v, d);
                if (got != conn) ++invariant_errors;
                if (conn) {
                    for (int x = v; x != 0; x = par[x]) rval[x] += d;
                }
            } else if (mode < 78) {  // PATH_SUM vs brute force
                bool conn = refConnected(radj, mark, token, u, v, &par);
                i128 got_sum = 0;
                int got_len = 0;
                bool got = small.pathSum(u, v, got_sum, got_len);
                if (got != conn) ++invariant_errors;
                if (conn) {
                    i128 expect_sum = 0;
                    int expect_len = 0;
                    for (int x = v; x != 0; x = par[x]) { expect_sum += rval[x]; ++expect_len; }
                    if (got_sum != expect_sum || got_len != expect_len) ++invariant_errors;
                }
            } else if (mode < 90) {  // PATH_MAX vs brute force
                bool conn = refConnected(radj, mark, token, u, v, &par);
                i128 got_max = 0;
                int got_len = 0;
                bool got = small.pathMax(u, v, got_max, got_len);
                if (got != conn) ++invariant_errors;
                if (conn) {
                    i128 expect_max = NEGINF;
                    int expect_len = 0;
                    for (int x = v; x != 0; x = par[x]) {
                        expect_max = std::max(expect_max, rval[x]);
                        ++expect_len;
                    }
                    if (got_max != expect_max || got_len != expect_len) ++invariant_errors;
                    if (neg_phase && got_max >= 0) ++invariant_errors;
                }
            } else if (mode < 96) {  // CONNECTED
                bool expect = refConnected(radj, mark, token, u, v);
                if (small.connected(u, v) != expect) ++invariant_errors;
            } else {  // SET_VAL, including 62-bit magnitudes
                i128 w;
                if (neg_phase) w = -static_cast<i128>(1 + rng.below(1000000));
                else if ((rng.next() & 7u) == 0) w = ((i128)1 << 62) - rng.below(1000);
                else if ((rng.next() & 7u) == 0) w = -((i128)1 << 62) + rng.below(1000);
                else w = static_cast<i128>(rng.below(2000001)) - 1000000;
                small.setVal(u, w);
                rval[u] = w;
            }
        }
    }

    // ---------- Part C: 20k-node online MST over 80k stream edges -----------
    const int kMstNodes = 20000;
    const int kMstEdges = 80000;
    MstEngine mst;
    mst.init(kMstNodes, static_cast<size_t>(kMstEdges));
    std::vector<KEdge> edges;
    edges.reserve(kMstEdges);
    for (int i = 1; i <= kMstEdges; ++i) {
        int u = rng.below(kMstNodes) + 1;
        int v = rng.below(kMstNodes) + 1;
        while (v == u) v = rng.below(kMstNodes) + 1;
        long long w;
        int pick = rng.below(32);
        if (pick == 0) w = static_cast<long long>(rng.next());
        else if (pick == 1) w = static_cast<long long>(rng.next() % 2000000001ULL) - 1000000000LL;
        else w = static_cast<long long>(rng.below(2000001)) - 1000000;
        long long replaced = -1;
        bool accepted = mst.add(static_cast<long long>(i), u, v, w, replaced);
        digest.feed64(static_cast<uint64_t>(accepted));
        digest.feed64(static_cast<uint64_t>(replaced));
        digest.feed64(static_cast<uint64_t>(w));
        edges.push_back(KEdge{u, v, w});
        if (mst.edgeCount() + mst.components() != kMstNodes) ++invariant_errors;
    }

    // Offline Kruskal reference over the exact same edge multiset.
    std::sort(edges.begin(), edges.end(), [](const KEdge& a, const KEdge& b) {
        return a.w < b.w;
    });
    DSU ref_dsu;
    ref_dsu.init(kMstNodes);
    i128 kruskal_weight = 0;
    int kruskal_used = 0;
    for (const KEdge& e : edges) {
        if (ref_dsu.unite(e.u, e.v)) {
            kruskal_weight += e.w;
            ++kruskal_used;
        }
    }
    int kruskal_components = kMstNodes - kruskal_used;
    bool mst_exact = (kruskal_weight == mst.totalWeight()) &&
                     (kruskal_components == mst.components()) &&
                     (kruskal_used == mst.edgeCount());
    if (!mst_exact) ++invariant_errors;

    const auto t_end = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t_end - t_start).count();

    struct rusage ru;
    std::memset(&ru, 0, sizeof(ru));
    getrusage(RUSAGE_SELF, &ru);
    // On macOS ru_maxrss is reported in bytes; on Linux in kilobytes.
    long rss_bytes = ru.ru_maxrss;
#if defined(__linux__)
    rss_bytes *= 1024;
#endif
    long peak_rss_mib = rss_bytes / (1024L * 1024L);
    (void)peak_rss_mib;

    char buf[64];
    std::string out;
    out += "{\"ok\":";
    out += (invariant_errors == 0 && mst_exact) ? "true" : "false";
    out += ",\"seconds\":";
    int n = std::snprintf(buf, sizeof(buf), "%.4f", seconds);
    out.append(buf, static_cast<size_t>(n));
    out += ",\"forest_nodes\":50000,\"forest_ops\":200000,\"mst_nodes\":20000,"
           "\"mst_stream_edges\":80000,\"mst_weight\":";
    appendI128(out, mst.totalWeight());
    out += ",\"kruskal_weight\":";
    appendI128(out, kruskal_weight);
    out += ",\"mst_exact\":";
    out += mst_exact ? "true" : "false";
    out += ",\"invariant_errors\":";
    out += std::to_string(invariant_errors);
    out += ",\"peak_rss_mib\":";
    out += std::to_string(peak_rss_mib);
    out += ",\"digest\":\"";
    n = std::snprintf(buf, sizeof(buf), "%016llx",
                      static_cast<unsigned long long>(digest.h));
    out.append(buf, static_cast<size_t>(n));
    out += "\"}\n";
    std::fwrite(out.data(), 1, out.size(), stdout);
    return (invariant_errors == 0 && mst_exact) ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc >= 3) return runScript(argv[2]);
    if (mode == "bench") return runBench();
    return 2;
}
