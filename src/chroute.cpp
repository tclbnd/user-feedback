#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <queue>
#include <sstream>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

constexpr int INF32 = 0x3f3f3f3f;

struct EdgeRec {
    int eid = -1;
    int u = 0;
    int v = 0;
    int w = 0;
};

class NaiveRouter {
public:
    void init(int n) {
        n_ = n;
        edges_.clear();
        eid_map_.clear();
        adj_.assign(n_, {});
        shortcuts_.assign(n_, {});
        built_ = false;
        queries_ = 0;
        updates_ = 0;
        total_settled_ = 0;
    }

    void add_edge(int eid, int u, int v, int64_t w) {
        int idx = (int)edges_.size();
        edges_.push_back({eid, u, v, (int)w}); // BUG: 32 位截断
        eid_map_[eid] = idx;
        // BUG: 平行边直接覆盖第一条找到的同端点边
        for (auto& kv : adj_[u]) {
            if (kv.first == v) {
                kv.second = (int)w;
                return;
            }
        }
        adj_[u].push_back({v, (int)w});
    }

    int64_t build() {
        // 占位快捷边：仅扫描 2 跳简单链并缓存静态快捷边，不做层次排序也不支持展开
        shortcuts_.assign(n_, {});
        int64_t sc = 0;
        for (int v = 0; v < n_; ++v) {
            if (adj_[v].size() == 1) {
                int w = adj_[v][0].first;
                int w2 = adj_[v][0].second;
                for (int u = 0; u < std::min(n_, 128); ++u) {
                    for (const auto& e : adj_[u]) {
                        if (e.first == v && u != w) {
                            shortcuts_[u].push_back({w, e.second + w2});
                            sc++;
                        }
                    }
                }
            }
        }
        built_ = true;
        return sc;
    }

    void update_edge(int eid, int64_t new_w) {
        auto it = eid_map_.find(eid);
        if (it == eid_map_.end()) return;
        EdgeRec& er = edges_[it->second];
        er.w = (int)new_w;
        // BUG: 仅覆盖 adj_ 中对应项，既不回退次短平行边，也不更新已缓存的 shortcuts_
        for (auto& kv : adj_[er.u]) {
            if (kv.first == er.v) {
                kv.second = (int)new_w;
                break;
            }
        }
        updates_++;
    }

    int64_t query(int s, int t, std::vector<int>* out_path = nullptr) {
        queries_++;
        if (s == t) {
            if (out_path) {
                out_path->clear();
                out_path->push_back(s);
            }
            return 0;
        }
        std::vector<int> dist(n_, INF32);
        std::vector<int> parent(n_, -1);
        using P = std::pair<int, int>;
        std::priority_queue<P, std::vector<P>, std::greater<P>> pq;
        dist[s] = 0;
        pq.push({0, s});
        int64_t settled = 0;

        while (!pq.empty()) {
            auto [d, u] = pq.top();
            pq.pop();
            if (d != dist[u]) continue;
            settled++;
            if (u == t) break;
            for (const auto& e : adj_[u]) {
                int nd = d + e.second;
                if (nd < dist[e.first]) {
                    dist[e.first] = nd;
                    parent[e.first] = u;
                    pq.push({nd, e.first});
                }
            }
            // BUG: 混用未更新且未展开的静态 shortcuts_
            if (built_) {
                for (const auto& sc : shortcuts_[u]) {
                    int nd = d + sc.second;
                    if (nd < dist[sc.first]) {
                        dist[sc.first] = nd;
                        parent[sc.first] = u;
                        pq.push({nd, sc.first});
                    }
                }
            }
        }
        total_settled_ += settled;
        if (dist[t] >= INF32) {
            if (out_path) out_path->clear();
            return -1;
        }
        if (out_path) {
            out_path->clear();
            for (int cur = t; cur != -1; cur = parent[cur]) out_path->push_back(cur);
            std::reverse(out_path->begin(), out_path->end());
        }
        return dist[t];
    }

    int node_count() const { return n_; }
    int edge_count() const { return (int)edges_.size(); }
    int64_t queries() const { return queries_; }
    int64_t updates() const { return updates_; }
    double avg_settled() const {
        return queries_ > 0 ? (double)total_settled_ / (double)queries_ : 0.0;
    }

private:
    int n_ = 0;
    std::vector<EdgeRec> edges_;
    std::unordered_map<int, int> eid_map_;
    std::vector<std::vector<std::pair<int, int>>> adj_;
    std::vector<std::vector<std::pair<int, int>>> shortcuts_;
    bool built_ = false;
    int64_t queries_ = 0;
    int64_t updates_ = 0;
    int64_t total_settled_ = 0;
};

struct BenchCase {
    int n = 0;
    struct RawEdge { int eid, u, v; int64_t w; };
    struct Op { int type; int a; int64_t b; }; // 0=UPDATE(eid,w), 1=QUERY(s,t), 2=PATH(s,t)
    std::vector<RawEdge> edges;
    std::vector<Op> ops;
};

static uint64_t splitmix64(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static BenchCase make_bench_case() {
    // 16 个 32x32 城市片区（共 16,384 节点），片区内部含非对称主干道、零权联络道与平行辅路，
    // 片区之间通过稀疏跨区单向高架与立交桥联通（真实城市低树宽结构）。
    BenchCase bc;
    const int ZONES = 16;
    const int G = 32;
    const int ZSZ = G * G;
    bc.n = ZONES * ZSZ;
    uint64_t rng = 0x20261211c4000264ULL;
    int eid = 0;
    auto add = [&](int u, int v, int64_t w) {
        bc.edges.push_back({eid++, u, v, w});
    };

    for (int z = 0; z < ZONES; ++z) {
        int base = z * ZSZ;
        for (int r = 0; r < G; ++r) {
            for (int c = 0; c < G; ++c) {
                int u = base + r * G + c;
                if (c + 1 < G) {
                    int v = u + 1;
                    int64_t w1 = 10 + (int64_t)(splitmix64(rng) % 90);
                    int64_t w2 = 10 + (int64_t)(splitmix64(rng) % 90);
                    add(u, v, w1);
                    add(v, u, w2);
                    if ((r == 8 || r == 24) && (c % 5 == 0)) {
                        // 平行辅路
                        add(u, v, w1 + 25);
                    }
                }
                if (r + 1 < G) {
                    int v = u + G;
                    int64_t w1 = 10 + (int64_t)(splitmix64(rng) % 90);
                    int64_t w2 = 10 + (int64_t)(splitmix64(rng) % 90);
                    add(u, v, w1);
                    add(v, u, w2);
                }
            }
        }
        // 片区内 2 条零权快速换乘通道
        add(base + 5 * G + 5, base + 5 * G + 6, 0);
        add(base + 20 * G + 10, base + 21 * G + 10, 0);
    }

    // 4x4 片区拓扑间的稀疏高架通道（每对相邻片区 2 条非对称通道 + 1 条平行备用匝道）
    std::vector<int> bridge_eids;
    for (int zr = 0; zr < 4; ++zr) {
        for (int zc = 0; zc < 4; ++zc) {
            int z = zr * 4 + zc;
            if (zc + 1 < 4) {
                int z2 = zr * 4 + (zc + 1);
                for (int k : {8, 23}) {
                    int u = z * ZSZ + k * G + (G - 1);
                    int v = z2 * ZSZ + k * G + 0;
                    bridge_eids.push_back(eid);
                    add(u, v, 120 + (int64_t)(splitmix64(rng) % 80));
                    add(u, v, 260 + (int64_t)(splitmix64(rng) % 80)); // 平行备用匝道
                    bridge_eids.push_back(eid);
                    add(v, u, 130 + (int64_t)(splitmix64(rng) % 80));
                }
            }
            if (zr + 1 < 4) {
                int z2 = (zr + 1) * 4 + zc;
                for (int k : {9, 22}) {
                    int u = z * ZSZ + (G - 1) * G + k;
                    int v = z2 * ZSZ + 0 * G + k;
                    bridge_eids.push_back(eid);
                    add(u, v, 140 + (int64_t)(splitmix64(rng) % 80));
                    bridge_eids.push_back(eid);
                    add(v, u, 150 + (int64_t)(splitmix64(rng) % 80));
                }
            }
        }
    }

    // 60 次动态改权穿插 3000 次混合查询（每 50 次查询插 1 次改权，含 200 次完整 PATH 展开）
    int upd_idx = 0;
    for (int i = 0; i < 3000; ++i) {
        if (i % 50 == 0 && upd_idx < 60) {
            int be = bridge_eids[upd_idx % bridge_eids.size()];
            int64_t nw = (upd_idx % 2 == 0) ? (600 + (upd_idx * 17) % 300) : (25 + (upd_idx * 13) % 70);
            bc.ops.push_back({0, be, nw});
            upd_idx++;
        }
        int s = (int)(splitmix64(rng) % bc.n);
        int t = (int)(splitmix64(rng) % bc.n);
        int kind = (i % 15 == 0) ? 2 : 1; // 200 次 PATH, 2800 次 QUERY
        bc.ops.push_back({kind, s, t});
    }
    return bc;
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        std::cerr << "cannot open " << path << "\n";
        return 1;
    }
    NaiveRouter rt;
    std::string line;
    std::vector<int> pbuf;
    while (std::getline(in, line)) {
        auto pos = line.find('#');
        if (pos != std::string::npos) line.resize(pos);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;
        if (cmd == "INIT") {
            int n; iss >> n;
            rt.init(n);
        } else if (cmd == "ADD_EDGE") {
            int eid, u, v; int64_t w;
            iss >> eid >> u >> v >> w;
            rt.add_edge(eid, u, v, w);
        } else if (cmd == "BUILD") {
            int64_t sc = rt.build();
            std::cout << "BUILD nodes=" << rt.node_count()
                      << " base_edges=" << rt.edge_count()
                      << " shortcuts=" << sc << "\n";
        } else if (cmd == "UPDATE") {
            int eid; int64_t nw;
            iss >> eid >> nw;
            rt.update_edge(eid, nw);
            std::cout << "UPDATE eid=" << eid << " w=" << nw << "\n";
        } else if (cmd == "QUERY") {
            int s, t; iss >> s >> t;
            int64_t d = rt.query(s, t, nullptr);
            if (d < 0) std::cout << "DIST " << s << " " << t << " INF\n";
            else std::cout << "DIST " << s << " " << t << " " << d << "\n";
        } else if (cmd == "PATH") {
            int s, t; iss >> s >> t;
            int64_t d = rt.query(s, t, &pbuf);
            if (d < 0) {
                std::cout << "PATH " << s << " " << t << " INF 0\n";
            } else {
                std::cout << "PATH " << s << " " << t << " " << d << " " << pbuf.size();
                for (int v : pbuf) std::cout << " " << v;
                std::cout << "\n";
            }
        } else if (cmd == "STATS") {
            std::cout << std::fixed << std::setprecision(2)
                      << "STATS queries=" << rt.queries()
                      << " updates=" << rt.updates()
                      << " avg_settled=" << rt.avg_settled() << "\n";
        }
    }
    return 0;
}

int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    BenchCase bc = make_bench_case();
    NaiveRouter rt;
    rt.init(bc.n);
    for (const auto& e : bc.edges) rt.add_edge(e.eid, e.u, e.v, e.w);
    rt.build();

    uint64_t chk = 1469598103934665603ULL;
    auto mix = [&](uint64_t v) {
        chk ^= v;
        chk *= 1099511628211ULL;
    };

    std::vector<int> pbuf;
    int qcnt = 0, ucnt = 0;
    for (const auto& op : bc.ops) {
        if (op.type == 0) {
            rt.update_edge(op.a, op.b);
            ucnt++;
        } else if (op.type == 1) {
            int64_t d = rt.query(op.a, (int)op.b, nullptr);
            mix(d < 0 ? 0xffffffffffffffffULL : (uint64_t)d);
            qcnt++;
        } else {
            int64_t d = rt.query(op.a, (int)op.b, &pbuf);
            mix(d < 0 ? 0xdeadbeefULL : ((uint64_t)d ^ 0x13579bdfULL));
            qcnt++;
        }
    }
    auto t1 = std::chrono::steady_clock::now();
    double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    std::cout << std::fixed << std::setprecision(2)
              << "BENCH nodes=" << bc.n
              << " edges=" << bc.edges.size()
              << " queries=" << qcnt
              << " updates=" << ucnt
              << " checksum=" << chk
              << " avg_settled=" << rt.avg_settled()
              << " elapsed_ms=" << ms << "\n";
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    if (argc >= 3 && std::string(argv[1]) == "run") {
        return run_script(argv[2]);
    }
    if (argc >= 2 && std::string(argv[1]) == "bench") {
        return run_bench();
    }
    std::cerr << "usage: chroute run <ops_file> | chroute bench\n";
    return 2;
}
