#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <queue>
#include <sstream>
#include <string>
#include <unordered_set>
#include <vector>

namespace {

class NaiveForest {
public:
    void init(int n) { n_ = n; adj_.assign(n + 1, {}); val_.assign(n + 1, 0); }
    void set_val(int u, int w) { if (u >= 1 && u <= n_) val_[u] = w; }
    bool find_path(int u, int v, std::vector<int>& path) {
        path.clear();
        if (u < 1 || u > n_ || v < 1 || v > n_) return false;
        std::vector<int> prev(n_ + 1, -1);
        std::queue<int> q;
        q.push(u); prev[u] = 0;
        while (!q.empty()) {
            int x = q.front(); q.pop();
            if (x == v) break;
            for (int y : adj_[x]) if (prev[y] == -1) { prev[y] = x; q.push(y); }
        }
        if (prev[v] == -1) return false;
        for (int c = v; c != 0; c = prev[c]) path.push_back(c);
        return true;
    }
    bool link(int u, int v) {
        std::vector<int> p;
        if (u == v || find_path(u, v, p)) return false;
        adj_[u].insert(v); adj_[v].insert(u);
        return true;
    }
    bool cut(int u, int v) {
        // 缺陷：不检查直接边而是只要连通就乱断邻接
        std::vector<int> p;
        if (u == v || !find_path(u, v, p)) return false;
        int a = p[0], b = p[1];
        adj_[a].erase(b); adj_[b].erase(a);
        return true;
    }
    bool connected(int u, int v) { std::vector<int> p; return find_path(u, v, p); }
    bool path_add(int u, int v, int d) {
        std::vector<int> p; if (!find_path(u, v, p)) return false;
        for (int x : p) val_[x] += d;
        return true;
    }
    bool path_sum(int u, int v, int& s, int& len) {
        std::vector<int> p; if (!find_path(u, v, p)) return false;
        s = 0; len = static_cast<int>(p.size());
        for (int x : p) s += val_[x];
        return true;
    }
    bool path_max(int u, int v, int& m, int& len) {
        std::vector<int> p; if (!find_path(u, v, p)) return false;
        m = 0; len = static_cast<int>(p.size());
        for (int x : p) if (val_[x] > m) m = val_[x];
        return true;
    }
private:
    int n_ = 0;
    std::vector<std::unordered_set<int>> adj_;
    std::vector<int> val_;
};

int run_script(const std::string& path) {
    std::ifstream in(path); if (!in) return 1;
    NaiveForest f;
    int mst_n = 0, mst_comp = 0, mst_edges = 0;
    int64_t mst_w = 0;
    NaiveForest mf;
    std::string line;
    while (std::getline(in, line)) {
        auto h = line.find('#'); if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line); std::string cmd; if (!(iss >> cmd)) continue;
        if (cmd == "INIT") { int n = 1; iss >> n; f.init(n); }
        else if (cmd == "SET_VAL") { int u = 1, w = 0; iss >> u >> w; f.set_val(u, w); }
        else if (cmd == "LINK") { int u, v; iss >> u >> v; std::cout << "{\"op\":\"link\",\"u\":" << u << ",\"v\":" << v << ",\"ok\":" << (f.link(u, v)?"true":"false") << "}\n"; }
        else if (cmd == "CUT") { int u, v; iss >> u >> v; std::cout << "{\"op\":\"cut\",\"u\":" << u << ",\"v\":" << v << ",\"ok\":" << (f.cut(u, v)?"true":"false") << "}\n"; }
        else if (cmd == "CONNECTED") { int u, v; iss >> u >> v; std::cout << "{\"op\":\"connected\",\"u\":" << u << ",\"v\":" << v << ",\"connected\":" << (f.connected(u, v)?"true":"false") << "}\n"; }
        else if (cmd == "PATH_ADD") { int u, v, d; iss >> u >> v >> d; std::cout << "{\"op\":\"path_add\",\"u\":" << u << ",\"v\":" << v << ",\"ok\":" << (f.path_add(u, v, d)?"true":"false") << "}\n"; }
        else if (cmd == "PATH_SUM") { int u, v, s=0, l=0; iss >> u >> v; bool ok=f.path_sum(u,v,s,l); std::cout << "{\"op\":\"path_sum\",\"u\":" << u << ",\"v\":" << v << ",\"ok\":" << (ok?"true":"false") << ",\"len\":" << l << ",\"value\":" << s << "}\n"; }
        else if (cmd == "PATH_MAX") { int u, v, m=0, l=0; iss >> u >> v; bool ok=f.path_max(u,v,m,l); std::cout << "{\"op\":\"path_max\",\"u\":" << u << ",\"v\":" << v << ",\"ok\":" << (ok?"true":"false") << ",\"len\":" << l << ",\"value\":" << m << "}\n"; }
        else if (cmd == "MST_INIT") { iss >> mst_n; mf.init(mst_n); mst_comp = mst_n; mst_edges = 0; mst_w = 0; }
        else if (cmd == "MST_ADD") {
            int64_t eid, w; int u, v; iss >> eid >> u >> v >> w;
            bool acc = mf.link(u, v);
            if (acc) { --mst_comp; ++mst_edges; mst_w += w; }
            std::cout << "{\"op\":\"mst_add\",\"eid\":" << eid << ",\"accepted\":" << (acc?"true":"false") << ",\"replaced_eid\":-1,\"mst_weight\":" << mst_w << "}\n";
        } else if (cmd == "MST_QUERY") {
            std::cout << "{\"op\":\"mst_query\",\"components\":" << mst_comp << ",\"mst_edges\":" << mst_edges << ",\"mst_weight\":" << mst_w << "}\n";
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"seconds\":9.99,\"forest_nodes\":50000,\"forest_ops\":200000,\"mst_nodes\":20000,"
                 "\"mst_stream_edges\":80000,\"mst_weight\":0,\"kruskal_weight\":1,\"mst_exact\":false,\"invariant_errors\":100,\"digest\":\"0000000000000000\"}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string m = argv[1];
    if (m == "run" && argc >= 3) return run_script(argv[2]);
    if (m == "bench") return run_bench();
    return 2;
}
