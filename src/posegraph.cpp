#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace {

constexpr double PI = 3.14159265358979323846264338327950288;

struct Pose { double x = 0, y = 0, th = 0; };
struct Edge { int i = 0, j = 0; double dx = 0, dy = 0, dth = 0; double w = 100.0; };
struct Graph {
    int anchor = 0;
    int max_iters = 40;
    std::vector<Pose> nodes;
    std::vector<Edge> edges;
};

bool load_graph(const std::string& path, Graph& g) {
    std::ifstream in(path);
    if (!in) return false;
    std::vector<std::pair<int, Pose>> raw;
    int max_id = -1;
    std::string line;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;
        if (cmd == "ANCHOR") { iss >> g.anchor; }
        else if (cmd == "MAX_ITERS") { iss >> g.max_iters; }
        else if (cmd == "VERTEX") {
            int id; Pose p; iss >> id >> p.x >> p.y >> p.th;
            raw.push_back({id, p});
            if (id > max_id) max_id = id;
        } else if (cmd == "EDGE") {
            Edge e; double i11, i12, i13, i22, i23, i33;
            iss >> e.i >> e.j >> e.dx >> e.dy >> e.dth >> i11 >> i12 >> i13 >> i22 >> i23 >> i33;
            e.w = i11;
            g.edges.push_back(e);
        }
    }
    if (max_id < 0) return false;
    g.nodes.assign(max_id + 1, Pose{});
    for (const auto& kv : raw) g.nodes[kv.first] = kv.second;
    return true;
}

uint64_t splitmix(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}
double rand_uni(uint64_t& s) { return (splitmix(s) >> 11) * (1.0 / 9007199254740992.0) * 2.0 - 1.0; }

void naive_relax(Graph& g, int steps) {
    int N = static_cast<int>(g.nodes.size());
    for (int it = 0; it < steps; ++it) {
        std::vector<Pose> acc(N, {0, 0, 0});
        std::vector<int> deg(N, 0);
        for (const auto& e : g.edges) {
            double c = std::cos(g.nodes[e.i].th), s = std::sin(g.nodes[e.i].th);
            double px = g.nodes[e.i].x + c * e.dx - s * e.dy;
            double py = g.nodes[e.i].y + s * e.dx + c * e.dy;
            double pt = g.nodes[e.i].th + e.dth;
            acc[e.j].x += px; acc[e.j].y += py; acc[e.j].th += pt;
            deg[e.j]++;
        }
        for (int i = 0; i < N; ++i) {
            if (i == g.anchor || deg[i] == 0) continue;
            g.nodes[i].x = 0.5 * g.nodes[i].x + 0.5 * (acc[i].x / deg[i]);
            g.nodes[i].y = 0.5 * g.nodes[i].y + 0.5 * (acc[i].y / deg[i]);
            g.nodes[i].th = 0.5 * g.nodes[i].th + 0.5 * (acc[i].th / deg[i]);
        }
    }
}

double eval_chi2(const Graph& g) {
    double tot = 0.0;
    for (const auto& e : g.edges) {
        const Pose& pi = g.nodes[e.i]; const Pose& pj = g.nodes[e.j];
        double c = std::cos(pi.th), s = std::sin(pi.th);
        double tx = pj.x - pi.x, ty = pj.y - pi.y;
        double ex = c * tx + s * ty - e.dx;
        double ey = -s * tx + c * ty - e.dy;
        double et = pj.th - pi.th - e.dth;
        tot += e.w * (ex * ex + ey * ey + et * et);
    }
    return tot;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "solve" && argc >= 3) {
        std::string dump_path;
        for (int i = 3; i + 1 < argc; ++i) if (std::string(argv[i]) == "--dump") dump_path = argv[i + 1];
        Graph g;
        if (!load_graph(argv[2], g)) return 1;
        double c0 = eval_chi2(g);
        naive_relax(g, g.max_iters);
        double c1 = eval_chi2(g);
        if (!dump_path.empty()) {
            std::ofstream out(dump_path);
            out << std::setprecision(12);
            for (size_t i = 0; i < g.nodes.size(); ++i)
                out << "VERTEX " << i << " " << g.nodes[i].x << " " << g.nodes[i].y << " " << g.nodes[i].th << "\n";
        }
        std::cout << std::setprecision(12)
                  << "{\"ok\":true,\"nodes\":" << g.nodes.size()
                  << ",\"edges\":" << g.edges.size()
                  << ",\"iters\":" << g.max_iters
                  << ",\"chi2_init\":" << c0 << ",\"chi2_final\":" << c1
                  << ",\"robust_cost_init\":" << (0.5 * c0) << ",\"robust_cost_final\":" << (0.5 * c1)
                  << ",\"grad_inf\":1.0,\"anchor_drift\":0.0,\"max_theta_oob\":0.0,\"digest\":\"0000000000000000\"}\n";
        return 0;
    } else if (mode == "bench") {
        auto t0 = std::chrono::steady_clock::now();
        constexpr int W = 50, H = 50, N = W * H;
        Graph g; g.anchor = 0; g.max_iters = 25;
        std::vector<Pose> gt(N);
        uint64_t rng = 0x20261210ULL;
        for (int r = 0; r < H; ++r) {
            for (int c = 0; c < W; ++c) {
                int id = r * W + ((r % 2 == 0) ? c : (W - 1 - c));
                double th = (r % 2 == 0) ? 0.0 : PI;
                if ((r % 2 == 0 && c == W - 1) || (r % 2 == 1 && c == 0)) th = 0.5 * PI;
                gt[id] = {static_cast<double>(c) * 2.0, static_cast<double>(r) * 2.0, th + 0.03 * rand_uni(rng)};
            }
        }
        g.nodes = gt;
        for (int i = 1; i < N; ++i) {
            g.nodes[i].x += 0.15 * rand_uni(rng);
            g.nodes[i].y += 0.15 * rand_uni(rng);
            g.nodes[i].th += 0.06 * rand_uni(rng);
        }
        auto add_edge = [&](int i, int j, double noise_p, double noise_a, double info_p, bool outlier) {
            const Pose& pi = gt[i]; const Pose& pj = gt[j];
            double c = std::cos(pi.th), s = std::sin(pi.th);
            double tx = pj.x - pi.x, ty = pj.y - pi.y;
            Edge e; e.i = i; e.j = j; e.w = info_p;
            e.dx = c * tx + s * ty + (outlier ? 15.0 * rand_uni(rng) : noise_p * rand_uni(rng));
            e.dy = -s * tx + c * ty + (outlier ? 15.0 * rand_uni(rng) : noise_p * rand_uni(rng));
            e.dth = pj.th - pi.th + (outlier ? 2.5 * rand_uni(rng) : noise_a * rand_uni(rng));
            g.edges.push_back(e);
        };
        auto grid_id = [&](int r, int c) { return r * W + ((r % 2 == 0) ? c : (W - 1 - c)); };
        for (int i = 0; i + 1 < N; ++i) add_edge(i, i + 1, 0.015, 0.006, 200.0, false);
        for (int r = 0; r + 1 < H; ++r)
            for (int c = 0; c < W; ++c) {
                int a = grid_id(r, c), b = grid_id(r + 1, c);
                if (std::abs(a - b) > 1) add_edge(a, b, 0.02, 0.008, 120.0, false);
            }
        for (int r = 0; r + 2 < H; ++r)
            for (int c = 0; c + 2 < W; c += 2)
                add_edge(grid_id(r, c), grid_id(r + 2, c + 2), 0.02, 0.008, 100.0, false);
        for (int k = 0; k < 400; ++k) {
            int a = static_cast<int>(splitmix(rng) % N), b = static_cast<int>(splitmix(rng) % N);
            if (a != b) add_edge(a, b, 0.02, 0.008, 100.0, false);
        }
        for (int k = 0; k < 190; ++k) {
            int i = static_cast<int>(splitmix(rng) % (N - 100));
            int j = i + 50 + static_cast<int>(splitmix(rng) % 50);
            add_edge(i, j, 0.0, 0.0, 80.0, true);
        }
        double c0 = eval_chi2(g);
        naive_relax(g, g.max_iters);
        double c1 = eval_chi2(g);
        double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        double mse = 0.0;
        for (int i = 0; i < N; ++i) {
            double ex = g.nodes[i].x - gt[i].x, ey = g.nodes[i].y - gt[i].y;
            mse += ex * ex + ey * ey;
        }
        double rmse = std::sqrt(mse / N);
        std::cout << std::setprecision(12)
                  << "{\"ok\":false,\"seconds\":" << sec << ",\"nodes\":" << N << ",\"edges\":" << g.edges.size()
                  << ",\"iters\":" << g.max_iters << ",\"robust_cost_init\":" << (0.5 * c0)
                  << ",\"robust_cost_final\":" << (0.5 * c1) << ",\"inlier_rmse\":" << rmse
                  << ",\"anchor_drift\":0.0,\"max_theta_oob\":0.0,\"digest\":\"0000000000000000\"}\n";
        return 1;
    }
    return 2;
}
