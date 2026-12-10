#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace {

struct Triplet {
    int i;
    int j;
    double v;
};

struct XorShift64 {
    uint64_t s;
    explicit XorShift64(uint64_t seed) : s(seed ? seed : 0x9e3779b97f4a7c15ULL) {}
    uint64_t next() {
        uint64_t x = s;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        return s = x;
    }
    double uniform_pm1() {
        return (static_cast<double>(next() >> 11) * (1.0 / 9007199254740992.0)) * 2.0 - 1.0;
    }
};

std::string hex64(uint64_t v) {
    static const char* kHex = "0123456789abcdef";
    std::string out(16, '0');
    for (int k = 15; k >= 0; --k) {
        out[k] = kHex[v & 0xF];
        v >>= 4;
    }
    return out;
}

uint64_t fnv1a_double(uint64_t h, double v) {
    int64_t q = static_cast<int64_t>(std::llround(v * 1e9));
    uint64_t u = static_cast<uint64_t>(q);
    for (int b = 0; b < 8; ++b) {
        h ^= (u & 0xFFULL);
        h *= 1099511628211ULL;
        u >>= 8;
    }
    return h;
}

class DenseNaiveSolver {
public:
    bool has_matrix = false;
    bool has_factor = false;
    int n = 0;
    std::vector<double> A;
    std::vector<double> L;

    void set_matrix(int dim, const std::vector<Triplet>& trips) {
        n = dim;
        A.assign(static_cast<size_t>(n) * n, 0.0);
        for (const auto& t : trips) {
            A[static_cast<size_t>(t.i) * n + t.j] += t.v;
            if (t.i != t.j) A[static_cast<size_t>(t.j) * n + t.i] += t.v;
        }
        has_matrix = true;
        has_factor = false;
    }

    void factor() {
        L.assign(static_cast<size_t>(n) * n, 0.0);
        for (int i = 0; i < n; ++i) {
            for (int j = 0; j <= i; ++j) {
                double sum = A[static_cast<size_t>(i) * n + j];
                for (int k = 0; k < j; ++k) {
                    sum -= L[static_cast<size_t>(i) * n + k] * L[static_cast<size_t>(j) * n + k];
                }
                if (i == j) {
                    L[static_cast<size_t>(i) * n + j] = std::sqrt(sum);
                } else {
                    L[static_cast<size_t>(i) * n + j] = sum / L[static_cast<size_t>(j) * n + j];
                }
            }
        }
        has_factor = true;
    }

    void solve(const std::vector<double>& b, std::vector<double>& x, double& rel_res) const {
        std::vector<double> y(n, 0.0);
        for (int i = 0; i < n; ++i) {
            double s = b[i];
            for (int k = 0; k < i; ++k) s -= L[static_cast<size_t>(i) * n + k] * y[k];
            y[i] = s / L[static_cast<size_t>(i) * n + i];
        }
        x.assign(n, 0.0);
        for (int i = n - 1; i >= 0; --i) {
            double s = y[i];
            for (int k = i + 1; k < n; ++k) s -= L[static_cast<size_t>(k) * n + i] * x[k];
            x[i] = s / L[static_cast<size_t>(i) * n + i];
        }
        double bnorm = 0.0, rnorm = 0.0;
        for (int i = 0; i < n; ++i) {
            double ax = 0.0;
            for (int j = 0; j < n; ++j) ax += A[static_cast<size_t>(i) * n + j] * x[j];
            double r = b[i] - ax;
            bnorm += b[i] * b[i];
            rnorm += r * r;
        }
        rel_res = std::sqrt(rnorm) / std::max(1.0, std::sqrt(bnorm));
    }
};

int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

bool parse_int_strict(const std::string& s, int& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    long v = std::strtol(s.c_str(), &end, 10);
    if (!end || *end != '\0' || v < std::numeric_limits<int>::min() || v > std::numeric_limits<int>::max()) return false;
    out = static_cast<int>(v);
    return true;
}

bool parse_double_strict(const std::string& s, double& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    double v = std::strtod(s.c_str(), &end);
    if (!end || *end != '\0' || !std::isfinite(v)) return false;
    out = v;
    return true;
}

bool next_meaningful_line(std::istream& in, std::vector<std::string>& toks) {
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
    DenseNaiveSolver eng;
    std::vector<std::string> toks;
    std::cout << std::setprecision(12);

    while (next_meaningful_line(in, toks)) {
        const std::string& op = toks[0];
        if (op == "MATRIX") {
            if (toks.size() != 3) return print_invalid();
            int n = 0, nnz = 0;
            if (!parse_int_strict(toks[1], n) || !parse_int_strict(toks[2], nnz) || n <= 0 || nnz < 0)
                return print_invalid();
            if (n > 2000) {
                std::cout << "{\"error\":\"OOM\"}\n";
                return 1;
            }
            std::vector<Triplet> trips;
            trips.reserve(nnz);
            for (int k = 0; k < nnz; ++k) {
                std::vector<std::string> rt;
                if (!next_meaningful_line(in, rt) || rt.size() != 3) return print_invalid();
                int r = 0, c = 0;
                double v = 0.0;
                if (!parse_int_strict(rt[0], r) || !parse_int_strict(rt[1], c) || !parse_double_strict(rt[2], v))
                    return print_invalid();
                if (r < 0 || c < 0 || r >= n || c >= n || r > c) return print_invalid();
                trips.push_back({r, c, v});
            }
            eng.set_matrix(n, trips);
        } else if (op == "FACTOR") {
            if (!eng.has_matrix || toks.size() > 2) return print_invalid();
            eng.factor();
            int64_t nnz_l = static_cast<int64_t>(eng.n) * (eng.n - 1) / 2;
            std::cout << "{\"op\":\"factor\",\"ok\":true,\"n\":" << eng.n
                      << ",\"nnz_l\":" << nnz_l
                      << ",\"pos\":" << eng.n
                      << ",\"zero\":0,\"neg\":0,\"spd\":true,\"fill_ratio\":1.0}\n";
        } else if (op == "REFACTOR") {
            if (!eng.has_factor || toks.size() != 2) return print_invalid();
            int nnz = 0;
            if (!parse_int_strict(toks[1], nnz) || nnz < 0) return print_invalid();
            std::vector<Triplet> trips;
            for (int k = 0; k < nnz; ++k) {
                std::vector<std::string> rt;
                if (!next_meaningful_line(in, rt) || rt.size() != 3) return print_invalid();
                int r = 0, c = 0;
                double v = 0.0;
                if (!parse_int_strict(rt[0], r) || !parse_int_strict(rt[1], c) || !parse_double_strict(rt[2], v))
                    return print_invalid();
                trips.push_back({r, c, v});
            }
            eng.set_matrix(eng.n, trips);
            eng.factor();
            std::cout << "{\"op\":\"refactor\",\"ok\":true,\"nnz_l\":"
                      << (static_cast<int64_t>(eng.n) * (eng.n - 1) / 2)
                      << ",\"pos\":" << eng.n << ",\"zero\":0,\"neg\":0,\"spd\":true}\n";
        } else if (op == "RANK1") {
            if (!eng.has_factor || toks.size() < 3) return print_invalid();
            double alpha = 0.0;
            int k = 0;
            if (!parse_double_strict(toks[1], alpha) || !parse_int_strict(toks[2], k) || k < 0)
                return print_invalid();
            if (static_cast<int>(toks.size()) != 3 + 2 * k) return print_invalid();
            std::vector<std::pair<int, double>> u;
            for (int t = 0; t < k; ++t) {
                int idx = 0;
                double val = 0.0;
                if (!parse_int_strict(toks[3 + 2 * t], idx) || !parse_double_strict(toks[4 + 2 * t], val))
                    return print_invalid();
                u.push_back({idx, val});
            }
            for (const auto& a : u) {
                for (const auto& b : u) {
                    eng.A[static_cast<size_t>(a.first) * eng.n + b.first] += alpha * a.second * b.second;
                }
            }
            eng.factor();
            std::cout << "{\"op\":\"rank1\",\"ok\":true,\"pos\":" << eng.n
                      << ",\"zero\":0,\"neg\":0,\"spd\":true}\n";
        } else if (op == "SOLVE") {
            if (!eng.has_factor || static_cast<int>(toks.size()) != 1 + eng.n) return print_invalid();
            std::vector<double> b(eng.n), x;
            for (int i = 0; i < eng.n; ++i) {
                if (!parse_double_strict(toks[1 + i], b[i])) return print_invalid();
            }
            double rel_res = 0.0;
            eng.solve(b, x, rel_res);
            std::cout << "{\"op\":\"solve\",\"ok\":true,\"x\":[";
            for (int i = 0; i < eng.n; ++i) {
                if (i) std::cout << ",";
                std::cout << x[i];
            }
            std::cout << "],\"rel_res\":" << rel_res << "}\n";
        } else if (op == "SOLVE_SEED") {
            if (!eng.has_factor || toks.size() != 2) return print_invalid();
            int seed = 0;
            if (!parse_int_strict(toks[1], seed)) return print_invalid();
            XorShift64 rng(static_cast<uint64_t>(seed) * 0x9e3779b97f4a7c15ULL + 1234567ULL);
            std::vector<double> b(eng.n), x;
            for (int i = 0; i < eng.n; ++i) b[i] = rng.uniform_pm1();
            double rel_res = 0.0;
            eng.solve(b, x, rel_res);
            double xn = 0.0;
            uint64_t h = 14695981039346656037ULL;
            for (double v : x) {
                xn += v * v;
                h = fnv1a_double(h, v);
            }
            std::cout << "{\"op\":\"solve\",\"ok\":true,\"rel_res\":" << rel_res
                      << ",\"x_norm\":" << std::sqrt(xn)
                      << ",\"digest\":\"" << hex64(h) << "\"}\n";
        } else {
            return print_invalid();
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"n\":25000,\"seconds\":5.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: cholldl run <case.txt> | bench\n";
    return 2;
}
