// cholldl.cpp
//
// Large-scale sparse symmetric LDL^T engine with:
//   * greedy exact Minimum-Degree fill-reducing ordering (ORDER) or natural
//     ordering (NONE), with symbolic pattern discovery integrated into the
//     elimination simulation;
//   * separated symbolic pattern and numeric LDL^T factorization;
//   * tolerance-based exact inertia (positive / zero / negative pivots) with
//     guarded divisions so that singular / indefinite inputs never produce
//     NaN or Inf;
//   * same-pattern low-overhead REFACTOR and exact sparse rank-1 updates
//     (A <- A + alpha v v^T) that reuse the ordering / symbolic structure and
//     only rebuild the pattern when a new coordinate falls outside the fill;
//   * high-accuracy triangular solves with an explicit relative residual.
//
// Pure standard C++17, no third-party dependencies.

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <new>
#include <sstream>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

#include <sys/resource.h>

namespace {

struct Triplet {
    int i;
    int j;
    double v;
};

struct Stats {
    int n = 0;
    int pos = 0;
    int zero = 0;
    int neg = 0;
    int64_t nnz_l = 0;       // strictly lower stored L nonzeros (off-diagonal)
    double fill_ratio = 0.0;
    bool spd = false;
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

// Deterministic FNV-1a over the raw IEEE-754 bytes of a double (no
// integer-cast overflow possible).
uint64_t fnv1a_bits(uint64_t h, double v) {
    uint64_t u = 0;
    std::memcpy(&u, &v, sizeof(u));
    for (int b = 0; b < 8; ++b) {
        h ^= (u & 0xFFULL);
        h *= 1099511628211ULL;
        u >>= 8;
    }
    return h;
}

std::string fmt_num(double v) {
    std::ostringstream os;
    os << std::setprecision(17) << v;
    return os.str();
}

long peak_rss_kib() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return -1;
#ifdef __APPLE__
    // On macOS ru_maxrss is reported in bytes.
    return ru.ru_maxrss / 1024L;
#else
    // On Linux (and most POSIX) ru_maxrss is reported in KiB.
    return ru.ru_maxrss;
#endif
}

uint64_t coord_key(int i, int j) {
    if (i > j) std::swap(i, j);
    return (static_cast<uint64_t>(static_cast<uint32_t>(i)) << 32) |
           static_cast<uint32_t>(j);
}

// Sort upper-triangle triplets by coordinate and merge duplicate coordinates
// by summing their values. Result is canonical (i <= j), unique coordinates.
std::vector<Triplet> merge_triplets(std::vector<Triplet> t) {
    std::sort(t.begin(), t.end(), [](const Triplet& a, const Triplet& b) {
        if (a.i != b.i) return a.i < b.i;
        return a.j < b.j;
    });
    std::vector<Triplet> out;
    out.reserve(t.size());
    for (const Triplet& x : t) {
        if (!out.empty() && out.back().i == x.i && out.back().j == x.j) {
            out.back().v += x.v;
        } else {
            out.push_back(x);
        }
    }
    return out;
}

class SparseLDL {
public:
    int n = 0;
    bool matrix_set = false;
    bool factor_done = false;

    // Canonical upper-triangle entries (coordinates unique while maintained
    // through setMatrix / refactor; rank-1 updates may append new keys).
    std::vector<Triplet> U;
    std::unordered_map<uint64_t, size_t> coord_index;

    double tol = 1e-12;

    // Symbolic structure in elimination (permuted) labels:
    //   order[k]      = original vertex eliminated at step k
    //   pos[orig]     = k such that order[k] == orig
    //   pat[k]        = sorted ordered row indices r > k with L[r,k] structural
    //   row_cols[r]   = sorted columns k whose pattern contains row r
    int order_mode = 0;  // 0 = ORDER (minimum degree), 1 = NONE (natural)
    std::vector<int> order;
    std::vector<int> pos;
    std::vector<std::vector<int>> pat;
    std::vector<std::vector<int>> row_cols;
    int64_t nnz_off = 0;
    bool symbolic_ok = false;

    // Numeric LDL^T: unit-lower L stored column-wise (Lrow/Lval per column
    // segment [Lp[k], Lp[k+1])); Dp[k] is the LDL diagonal pivot.
    std::vector<int> Lp;
    std::vector<int> Lrow;
    std::vector<double> Lval;
    std::vector<double> Dp;

    Stats last_stats;

    void set_matrix(int dim, std::vector<Triplet> trips) {
        n = dim;
        U = merge_triplets(std::move(trips));
        rebuild_coord_index();
        compute_tolerance();
        matrix_set = true;
        factor_done = false;
        symbolic_ok = false;
        order.clear();
        pos.assign(n, -1);
        pat.clear();
        row_cols.clear();
        Lp.clear();
        Lrow.clear();
        Lval.clear();
        Dp.clear();
        last_stats = Stats{};
        last_stats.n = n;
    }

    // Replace the numerical values / pattern source for a REFACTOR command,
    // keeping the existing ordering and symbolic structure when every new
    // coordinate is already covered by the recorded fill pattern.
    Stats refactor(std::vector<Triplet> trips) {
        U = merge_triplets(std::move(trips));
        rebuild_coord_index();
        compute_tolerance();
        factor_done = false;
        if (!symbolic_ok) {
            return factor(0);
        }
        if (!pattern_covers_u()) {
            std::vector<std::vector<int>> g = build_adj();
            symbolic_from_sequence(g, order);
        }
        return assemble_numeric();
    }

    // Apply A <- A + alpha * v v^T where v is given as sparse (index, value)
    // components; duplicate indices are summed first. Reuses the symbolic
    // structure whenever possible.
    Stats rank1_update(double alpha, const std::vector<std::pair<int, double>>& uv) {
        std::vector<std::pair<int, double>> v = uv;
        std::sort(v.begin(), v.end(),
                  [](const std::pair<int, double>& a, const std::pair<int, double>& b) {
                      return a.first < b.first;
                  });
        // Aggregate repeated indices.
        std::vector<std::pair<int, double>> w;
        w.reserve(v.size());
        for (const auto& p : v) {
            if (!w.empty() && w.back().first == p.first) w.back().second += p.second;
            else w.push_back(p);
        }

        for (size_t t = 0; t < w.size(); ++t) {
            for (size_t s = t; s < w.size(); ++s) {
                int i = w[t].first;
                int j = w[s].first;
                double delta = alpha * w[t].second * w[s].second;
                add_upper_delta(i, j, delta);
            }
        }

        compute_tolerance();
        factor_done = false;
        if (!symbolic_ok) {
            return factor(0);
        }
        if (!pattern_covers_u()) {
            std::vector<std::vector<int>> g = build_adj();
            symbolic_from_sequence(g, order);
        }
        return assemble_numeric();
    }

    Stats factor(int mode) {
        if (!matrix_set) return last_stats;
        order_mode = mode;
        std::vector<std::vector<int>> g = build_adj();
        if (mode == 1) {
            order.resize(n);
            for (int i = 0; i < n; ++i) order[i] = i;
            symbolic_from_sequence(g, order);
        } else {
            symbolic_minimum_degree(g);
        }
        return assemble_numeric();
    }

    // Solve A x = b. Returns false (and leaves x untouched) when the factor
    // reports any tolerance-zero pivot, i.e. the system is singular per the
    // protocol's inertia rule.
    bool solve(const std::vector<double>& b, std::vector<double>& x, double& rel_res) const {
        if (!factor_done || last_stats.zero != 0) return false;

        std::vector<double> y(n, 0.0);
        for (int k = 0; k < n; ++k) y[k] = b[order[k]];

        // Forward substitution L y = b (unit diagonal).
        for (int k = 0; k < n; ++k) {
            double yk = y[k];
            for (int q = Lp[k]; q < Lp[k + 1]; ++q) {
                y[Lrow[q]] -= Lval[q] * yk;
            }
        }

        // D scaling: z = D^{-1} y. Every pivot is strictly beyond tol here.
        std::vector<double> z(n, 0.0);
        for (int k = 0; k < n; ++k) z[k] = y[k] / Dp[k];

        // Back substitution L^T x = z.
        std::vector<double> xo(n, 0.0);
        for (int i = n - 1; i >= 0; --i) {
            double s = z[i];
            for (int q = Lp[i]; q < Lp[i + 1]; ++q) {
                s -= Lval[q] * xo[Lrow[q]];
            }
            xo[i] = s;
        }

        x.assign(n, 0.0);
        for (int k = 0; k < n; ++k) x[order[k]] = xo[k];

        rel_res = compute_rel_residual(b, x);
        return true;
    }

    double compute_rel_residual(const std::vector<double>& b, const std::vector<double>& x) const {
        std::vector<double> ax(n, 0.0);
        for (const Triplet& t : U) {
            ax[t.i] += t.v * x[t.j];
            if (t.i != t.j) ax[t.j] += t.v * x[t.i];
        }
        double bnorm2 = 0.0;
        double rnorm2 = 0.0;
        for (int i = 0; i < n; ++i) {
            double r = b[i] - ax[i];
            bnorm2 += b[i] * b[i];
            rnorm2 += r * r;
        }
        double bnorm = std::sqrt(bnorm2);
        double rnorm = std::sqrt(rnorm2);
        return rnorm / std::max(1.0, bnorm);
    }

private:
    void rebuild_coord_index() {
        coord_index.clear();
        coord_index.reserve(U.size() * 2 + 16);
        for (size_t k = 0; k < U.size(); ++k) {
            coord_index.emplace(coord_key(U[k].i, U[k].j), k);
        }
    }

    void compute_tolerance() {
        double mx = 1.0;
        for (const Triplet& t : U) {
            if (t.i == t.j) mx = std::max(mx, std::fabs(t.v));
        }
        tol = 1e-12 * mx;
    }

    void add_upper_delta(int i, int j, double delta) {
        uint64_t key = coord_key(i, j);
        auto it = coord_index.find(key);
        if (it != coord_index.end()) {
            U[it->second].v += delta;
        } else {
            int lo = std::min(i, j);
            int hi = std::max(i, j);
            size_t idx = U.size();
            U.push_back(Triplet{lo, hi, delta});
            coord_index.emplace(key, idx);
        }
    }

    std::vector<std::vector<int>> build_adj() const {
        std::vector<std::vector<int>> g(n);
        for (const Triplet& t : U) {
            if (t.i == t.j) continue;
            g[t.i].push_back(t.j);
            g[t.j].push_back(t.i);
        }
        for (auto& a : g) {
            std::sort(a.begin(), a.end());
            a.erase(std::unique(a.begin(), a.end()), a.end());
        }
        return g;
    }

    void build_row_cols() {
        row_cols.assign(n, {});
        for (int k = 0; k < n; ++k) {
            for (int r : pat[k]) row_cols[r].push_back(k);
        }
    }

    bool pattern_covers_u() const {
        for (const Triplet& t : U) {
            if (t.i == t.j) continue;
            int a = pos[t.i];
            int b = pos[t.j];
            int k = std::min(a, b);
            int r = std::max(a, b);
            const std::vector<int>& p = pat[k];
            if (!std::binary_search(p.begin(), p.end(), r)) return false;
        }
        return true;
    }

    // Add the clique among the active neighbours nb of a pivot using mark
    // stamps instead of sorted-vector insertion. Maintains symmetric,
    // duplicate-free adjacency g. If deg is non-null it is the exact active
    // degree array: the pivot-removal decrement is done by the caller and
    // every newly created clique edge increments both endpoints here.
    int clique_fill(std::vector<std::vector<int>>& g, const std::vector<int>& nb,
                    std::vector<uint64_t>& seen, uint64_t& stamp,
                    std::vector<int>* deg) {
        int new_edges = 0;
        for (int u : nb) {
            ++stamp;
            for (int y : g[u]) seen[y] = stamp;
            for (int x : nb) {
                if (x == u || seen[x] == stamp) continue;
                // Edge (u,x) is missing: insert symmetrically.
                g[u].push_back(x);
                g[x].push_back(u);
                seen[x] = stamp;
                ++new_edges;
                if (deg != nullptr) {
                    ++(*deg)[u];
                    ++(*deg)[x];
                }
            }
        }
        return new_edges;
    }

    // Symbolic elimination under a caller-supplied elimination sequence
    // (seq[k] is the original vertex eliminated at step k). Produces pat in
    // permuted labels. Used for FACTOR NONE and for pattern rebuilds.
    void symbolic_from_sequence(const std::vector<std::vector<int>>& g0,
                                const std::vector<int>& seq) {
        order = seq;
        pos.assign(n, -1);
        for (int k = 0; k < n; ++k) pos[seq[k]] = k;

        std::vector<std::vector<int>> g = g0;
        std::vector<unsigned char> alive(n, 1);
        std::vector<uint64_t> seen(n, 0);
        uint64_t stamp = 0;
        pat.assign(n, {});
        nnz_off = 0;

        for (int k = 0; k < n; ++k) {
            int v = seq[k];
            alive[v] = 0;

            std::vector<int> nb;
            nb.reserve(g[v].size());
            for (int x : g[v]) {
                if (alive[x]) nb.push_back(x);
            }
            std::sort(nb.begin(), nb.end());
            nb.erase(std::unique(nb.begin(), nb.end()), nb.end());

            std::vector<int>& dst = pat[k];
            dst.reserve(nb.size());
            for (int x : nb) dst.push_back(pos[x]);
            std::sort(dst.begin(), dst.end());
            dst.erase(std::unique(dst.begin(), dst.end()), dst.end());
            nnz_off += static_cast<int64_t>(dst.size());

            clique_fill(g, nb, seen, stamp, nullptr);
        }
        build_row_cols();
        symbolic_ok = true;
    }

    // Greedy exact Minimum-Degree ordering with a lazy bucket priority queue.
    // The elimination simulation simultaneously yields the symbolic pattern.
    void symbolic_minimum_degree(const std::vector<std::vector<int>>& g0) {
        std::vector<std::vector<int>> g = g0;
        std::vector<unsigned char> alive(n, 1);
        std::vector<int> deg(n, 0);
        std::vector<std::vector<int>> bucket(n + 1);
        std::vector<uint64_t> seen(n, 0);
        uint64_t stamp = 0;

        for (int v = 0; v < n; ++v) {
            deg[v] = static_cast<int>(g[v].size());
            bucket[deg[v]].push_back(v);
        }

        std::vector<int> seq(n);
        std::vector<std::vector<int>> pat_orig(n);
        int cur = 0;

        auto pick_vertex = [&](int& level) -> int {
            for (;;) {
                while (level <= n && bucket[level].empty()) ++level;
                if (level > n) {
                    level = 0;  // safety: re-scan and drain stale entries
                    continue;
                }
                std::vector<int>& b = bucket[level];
                while (!b.empty()) {
                    int x = b.back();
                    b.pop_back();
                    if (alive[x] && deg[x] == level) return x;
                }
                // This bucket contained only stale entries; loop advances.
            }
        };

        for (int k = 0; k < n; ++k) {
            int v = pick_vertex(cur);
            seq[k] = v;
            alive[v] = 0;

            std::vector<int> nb;
            nb.reserve(g[v].size());
            for (int x : g[v]) {
                if (alive[x]) nb.push_back(x);
            }
            std::sort(nb.begin(), nb.end());
            nb.erase(std::unique(nb.begin(), nb.end()), nb.end());
            pat_orig[k] = nb;

            // Removing v deletes the active edges (v, u) for every neighbour.
            for (int u : nb) --deg[u];

            // Add the clique fill; new edges raise the exact active degree.
            clique_fill(g, nb, seen, stamp, &deg);

            int min_nd = cur;
            for (int u : nb) {
                int nd = deg[u];
                if (nd < 0) nd = 0;  // defensive
                deg[u] = nd;
                bucket[nd].push_back(u);
                min_nd = std::min(min_nd, nd);
            }
            if (min_nd < cur) cur = min_nd;
        }

        order = std::move(seq);
        pos.assign(n, -1);
        for (int k = 0; k < n; ++k) pos[order[k]] = k;

        pat.assign(n, {});
        nnz_off = 0;
        for (int k = 0; k < n; ++k) {
            std::vector<int>& dst = pat[k];
            dst.reserve(pat_orig[k].size());
            for (int x : pat_orig[k]) dst.push_back(pos[x]);
            std::sort(dst.begin(), dst.end());
            dst.erase(std::unique(dst.begin(), dst.end()), dst.end());
            nnz_off += static_cast<int64_t>(dst.size());
        }
        build_row_cols();
        symbolic_ok = true;
    }

    void build_csc(std::vector<int>& Ap, std::vector<int>& Ai,
                   std::vector<double>& Ax) const {
        std::vector<std::vector<std::pair<int, double>>> cols(n);
        for (const Triplet& t : U) {
            int a = pos[t.i];
            int b = pos[t.j];
            cols[b].emplace_back(a, t.v);
            if (t.i != t.j) cols[a].emplace_back(b, t.v);
        }
        Ap.assign(n + 1, 0);
        for (int c = 0; c < n; ++c) {
            Ap[c + 1] = Ap[c] + static_cast<int>(cols[c].size());
        }
        Ai.resize(static_cast<size_t>(Ap[n]));
        Ax.resize(static_cast<size_t>(Ap[n]));
        for (int c = 0; c < n; ++c) {
            auto& e = cols[c];
            std::sort(e.begin(), e.end(),
                      [](const std::pair<int, double>& x,
                         const std::pair<int, double>& y) { return x.first < y.first; });
            int base = Ap[c];
            for (size_t p = 0; p < e.size(); ++p) {
                Ai[base + static_cast<int>(p)] = e[p].first;
                Ax[base + static_cast<int>(p)] = e[p].second;
            }
        }
    }

    // Up-looking column-wise numeric LDL^T using the fixed symbolic pattern.
    // For column k:
    //   w[i] = A[k,i] - sum_{p<k, L[k,p]!=0} L[i,p] D[p] L[k,p]
    // gives D[k] = w[k] and L[i,k] = w[i] / D[k].
    void numeric_ldl(const std::vector<int>& Ap, const std::vector<int>& Ai,
                     const std::vector<double>& Ax) {
        std::vector<double> w(n, 0.0);
        std::vector<uint64_t> mark(n, 0);
        uint64_t stamp = 0;

        pos_n = 0;
        zero_n = 0;
        neg_n = 0;

        for (int k = 0; k < n; ++k) {
            ++stamp;

            // Seed the workspace with the original (permuted) A column k.
            for (int p = Ap[k]; p < Ap[k + 1]; ++p) {
                int r = Ai[p];
                w[r] = Ax[p];
                mark[r] = stamp;
            }

            // Apply every prior factor column p that has L[k,p] != 0.
            for (int pc : row_cols[k]) {
                int lo = Lp[pc];
                int hi = Lp[pc + 1];
                auto it = std::lower_bound(Lrow.begin() + lo, Lrow.begin() + hi, k);
                int qi = static_cast<int>(it - Lrow.begin());
                double lkp = Lval[qi];
                double dp = Dp[pc];
                double t = dp * lkp;

                if (mark[pc] != stamp) {
                    w[pc] = 0.0;
                    mark[pc] = stamp;
                }
                w[pc] -= t;  // L[pc,pc] = 1

                for (int q = lo; q < hi; ++q) {
                    int r = Lrow[q];
                    double lip = Lval[q];
                    if (mark[r] != stamp) {
                        w[r] = 0.0;
                        mark[r] = stamp;
                    }
                    w[r] -= lip * t;
                }
            }

            if (mark[k] != stamp) {
                w[k] = 0.0;
                mark[k] = stamp;
            }
            double dk = w[k];
            Dp[k] = dk;

            double inv = 0.0;  // only used when the pivot is safely nonzero
            if (!std::isfinite(dk)) {
                // Defensive: an overflowed pivot is reported as zero and the
                // column is neutralised; no illegal float is ever emitted.
                ++zero_n;
                Dp[k] = 0.0;
            } else if (std::fabs(dk) <= tol) {
                ++zero_n;  // tolerance-zero pivot; never divide by it
            } else if (dk > 0.0) {
                ++pos_n;
                inv = 1.0 / dk;
            } else {
                ++neg_n;
                inv = 1.0 / dk;
            }

            int base = Lp[k];
            for (int t = 0; t < static_cast<int>(pat[k].size()); ++t) {
                int r = pat[k][t];
                double wr = (mark[r] == stamp) ? w[r] : 0.0;
                double lv = wr * inv;
                if (!std::isfinite(lv)) lv = 0.0;  // keep the factor finite
                Lval[base + t] = lv;
            }
        }
    }

    int pos_n = 0;
    int zero_n = 0;
    int neg_n = 0;

    Stats assemble_numeric() {
        Lp.assign(n + 1, 0);
        for (int k = 0; k < n; ++k) {
            Lp[k + 1] = Lp[k] + static_cast<int>(pat[k].size());
        }
        Lrow.resize(static_cast<size_t>(nnz_off));
        Lval.assign(static_cast<size_t>(nnz_off), 0.0);
        for (int k = 0; k < n; ++k) {
            int base = Lp[k];
            for (int t = 0; t < static_cast<int>(pat[k].size()); ++t) {
                Lrow[base + t] = pat[k][t];
            }
        }
        Dp.assign(n, 0.0);

        std::vector<int> Ap, Ai;
        std::vector<double> Ax;
        build_csc(Ap, Ai, Ax);
        numeric_ldl(Ap, Ai, Ax);

        factor_done = true;
        last_stats.n = n;
        last_stats.pos = pos_n;
        last_stats.zero = zero_n;
        last_stats.neg = neg_n;
        last_stats.nnz_l = nnz_off;
        last_stats.fill_ratio =
            (n > 1) ? static_cast<double>(nnz_off) /
                          (static_cast<double>(n) * (n - 1.0) / 2.0)
                    : 0.0;
        last_stats.spd = (pos_n == n && zero_n == 0 && neg_n == 0);
        return last_stats;
    }
};

int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

bool parse_int_strict(const std::string& s, int& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    errno = 0;
    long v = std::strtol(s.c_str(), &end, 10);
    if (!end || *end != '\0' || errno == ERANGE ||
        v < std::numeric_limits<int>::min() ||
        v > std::numeric_limits<int>::max()) {
        return false;
    }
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

    SparseLDL eng;
    std::vector<std::string> toks;
    std::cout << std::setprecision(17);

    while (next_meaningful_line(in, toks)) {
        const std::string& op = toks[0];

        if (op == "MATRIX") {
            if (toks.size() != 3) return print_invalid();
            int n = 0, nnz = 0;
            if (!parse_int_strict(toks[1], n) || !parse_int_strict(toks[2], nnz) ||
                n <= 0 || nnz < 0) {
                return print_invalid();
            }
            std::vector<Triplet> trips;
            trips.reserve(static_cast<size_t>(nnz));
            for (int k = 0; k < nnz; ++k) {
                std::vector<std::string> rt;
                if (!next_meaningful_line(in, rt) || rt.size() != 3) return print_invalid();
                int r = 0, c = 0;
                double v = 0.0;
                if (!parse_int_strict(rt[0], r) || !parse_int_strict(rt[1], c) ||
                    !parse_double_strict(rt[2], v)) {
                    return print_invalid();
                }
                if (r < 0 || c < 0 || r >= n || c >= n || r > c) return print_invalid();
                trips.push_back(Triplet{r, c, v});
            }
            eng.set_matrix(n, std::move(trips));
        } else if (op == "FACTOR") {
            if (!eng.matrix_set || toks.size() > 2) return print_invalid();
            int mode = 0;  // ORDER
            if (toks.size() == 2) {
                if (toks[1] == "ORDER") mode = 0;
                else if (toks[1] == "NONE") mode = 1;
                else return print_invalid();
            }
            Stats s = eng.factor(mode);
            std::cout << "{\"op\":\"factor\",\"ok\":true,\"n\":" << s.n
                      << ",\"nnz_l\":" << s.nnz_l
                      << ",\"pos\":" << s.pos << ",\"zero\":" << s.zero
                      << ",\"neg\":" << s.neg << ",\"spd\":" << (s.spd ? "true" : "false")
                      << ",\"fill_ratio\":" << fmt_num(s.fill_ratio) << "}\n";
        } else if (op == "REFACTOR") {
            if (!eng.factor_done || toks.size() != 2) return print_invalid();
            int nnz = 0;
            if (!parse_int_strict(toks[1], nnz) || nnz < 0) return print_invalid();
            std::vector<Triplet> trips;
            trips.reserve(static_cast<size_t>(nnz));
            for (int k = 0; k < nnz; ++k) {
                std::vector<std::string> rt;
                if (!next_meaningful_line(in, rt) || rt.size() != 3) return print_invalid();
                int r = 0, c = 0;
                double v = 0.0;
                if (!parse_int_strict(rt[0], r) || !parse_int_strict(rt[1], c) ||
                    !parse_double_strict(rt[2], v)) {
                    return print_invalid();
                }
                if (r < 0 || c < 0 || r >= eng.n || c >= eng.n || r > c)
                    return print_invalid();
                trips.push_back(Triplet{r, c, v});
            }
            Stats s = eng.refactor(std::move(trips));
            std::cout << "{\"op\":\"refactor\",\"ok\":true,\"nnz_l\":" << s.nnz_l
                      << ",\"pos\":" << s.pos << ",\"zero\":" << s.zero
                      << ",\"neg\":" << s.neg << ",\"spd\":" << (s.spd ? "true" : "false")
                      << "}\n";
        } else if (op == "RANK1") {
            if (!eng.factor_done || toks.size() < 3) return print_invalid();
            double alpha = 0.0;
            int k = 0;
            if (!parse_double_strict(toks[1], alpha) ||
                !parse_int_strict(toks[2], k) || k < 0) {
                return print_invalid();
            }
            int64_t expected = 3LL + 2LL * static_cast<int64_t>(k);
            if (static_cast<int64_t>(toks.size()) != expected) return print_invalid();
            std::vector<std::pair<int, double>> u;
            u.reserve(static_cast<size_t>(k));
            for (int t = 0; t < k; ++t) {
                int idx = 0;
                double val = 0.0;
                if (!parse_int_strict(toks[3 + 2 * t], idx) ||
                    !parse_double_strict(toks[4 + 2 * t], val)) {
                    return print_invalid();
                }
                if (idx < 0 || idx >= eng.n) return print_invalid();
                u.emplace_back(idx, val);
            }
            Stats s = eng.rank1_update(alpha, u);
            std::cout << "{\"op\":\"rank1\",\"ok\":true,\"pos\":" << s.pos
                      << ",\"zero\":" << s.zero << ",\"neg\":" << s.neg
                      << ",\"spd\":" << (s.spd ? "true" : "false") << "}\n";
        } else if (op == "SOLVE") {
            if (!eng.factor_done) return print_invalid();
            if (static_cast<int64_t>(toks.size()) != 1LL + eng.n) return print_invalid();
            std::vector<double> b(static_cast<size_t>(eng.n));
            for (int i = 0; i < eng.n; ++i) {
                if (!parse_double_strict(toks[1 + i], b[i])) return print_invalid();
            }
            std::vector<double> x;
            double rel_res = 0.0;
            if (!eng.solve(b, x, rel_res)) {
                std::cout << "{\"op\":\"solve\",\"ok\":false,\"error\":\"SINGULAR\"}\n";
                continue;
            }
            std::cout << "{\"op\":\"solve\",\"ok\":true,\"x\":[";
            for (int i = 0; i < eng.n; ++i) {
                if (i) std::cout << ",";
                std::cout << fmt_num(x[i]);
            }
            std::cout << "],\"rel_res\":" << fmt_num(rel_res) << "}\n";
        } else if (op == "SOLVE_SEED") {
            if (!eng.factor_done || toks.size() != 2) return print_invalid();
            int seed = 0;
            if (!parse_int_strict(toks[1], seed)) return print_invalid();
            XorShift64 rng(static_cast<uint64_t>(seed) * 0x9e3779b97f4a7c15ULL + 1234567ULL);
            std::vector<double> b(static_cast<size_t>(eng.n));
            for (int i = 0; i < eng.n; ++i) b[i] = rng.uniform_pm1();
            std::vector<double> x;
            double rel_res = 0.0;
            if (!eng.solve(b, x, rel_res)) {
                std::cout << "{\"op\":\"solve\",\"ok\":false,\"error\":\"SINGULAR\"}\n";
                continue;
            }
            double xn2 = 0.0;
            uint64_t h = 14695981039346656037ULL;
            for (double v : x) {
                xn2 += v * v;
                h = fnv1a_bits(h, v);
            }
            std::cout << "{\"op\":\"solve\",\"ok\":true,\"rel_res\":" << fmt_num(rel_res)
                      << ",\"x_norm\":" << fmt_num(std::sqrt(xn2))
                      << ",\"digest\":\"" << hex64(h) << "\"}\n";
        } else {
            return print_invalid();
        }
    }
    return 0;
}

// Deterministic 25,000-dimensional benchmark: a 150x166 5-point finite
// difference grid (24,900 nodes) plus a 9x11 auxiliary block (99 nodes) and
// one global hub vertex (index 0) coupled with weight 0.5 to all 12,450 nodes
// of the even grid rows. The hub is numbered first, which makes natural-order
// elimination explode into a dense star clique; the Minimum-Degree ordering
// pushes the hub to the late frontier and keeps the factor sparse.
int run_bench() {
    const int GW = 150;
    const int GH = 166;
    const int NG = GW * GH;          // 24900 main grid nodes
    const int EXW = 9;
    const int EXH = 11;
    const int NEX = EXW * EXH;       // 99 auxiliary nodes
    const int n = 1 + NG + NEX;      // exactly 25000
    const int HUB = 0;
    const int MAIN_BASE = 1;
    const int EX_BASE = 1 + NG;      // 24901

    std::vector<Triplet> T;
    T.reserve(110000);
    auto put = [&](int i, int j, double v) {
        if (i > j) std::swap(i, j);
        T.push_back(Triplet{i, j, v});
    };

    // Main 5-point grid: diagonal = 1 (grounding/mass) + graph degree so the
    // non-hub block is I + graph Laplacian and strictly positive definite.
    for (int r = 0; r < GH; ++r) {
        for (int c = 0; c < GW; ++c) {
            int id = MAIN_BASE + r * GW + c;
            int deg = (c > 0 ? 1 : 0) + (c + 1 < GW ? 1 : 0) +
                      (r > 0 ? 1 : 0) + (r + 1 < GH ? 1 : 0);
            if (r == 0 && c == 0) ++deg;  // bridge to auxiliary block
            put(id, id, 1.0 + static_cast<double>(deg));
            if (c + 1 < GW) put(id, id + 1, -1.0);
            if (r + 1 < GH) put(id, id + GW, -1.0);
        }
    }

    // Auxiliary 9x11 block, bridged to the main grid corner.
    for (int er = 0; er < EXH; ++er) {
        for (int ec = 0; ec < EXW; ++ec) {
            int id = EX_BASE + er * EXW + ec;
            int deg = (ec > 0 ? 1 : 0) + (ec + 1 < EXW ? 1 : 0) +
                      (er > 0 ? 1 : 0) + (er + 1 < EXH ? 1 : 0);
            if (er == 0 && ec == 0) ++deg;  // bridge
            put(id, id, 1.0 + static_cast<double>(deg));
            if (ec + 1 < EXW) put(id, id + 1, -1.0);
            if (er + 1 < EXH) put(id, id + EXW, -1.0);
        }
    }
    put(MAIN_BASE, EX_BASE, -1.0);  // single local coupling between blocks

    // Global hub star: coupled to every even grid row (12,450 local points).
    const double w = 0.5;
    int star = 0;
    for (int r = 0; r < GH; r += 2) {
        for (int c = 0; c < GW; ++c) {
            int id = MAIN_BASE + r * GW + c;
            put(HUB, id, -w);
            ++star;
        }
    }
    // Hub diagonal keeps the full block SPD (Schur complement >= 1 + m/4).
    put(HUB, HUB, 1.0 + w * static_cast<double>(star));

    const auto t0 = std::chrono::steady_clock::now();

    SparseLDL eng;
    eng.set_matrix(n, std::move(T));
    const auto tf0 = std::chrono::steady_clock::now();
    Stats fst = eng.factor(0);  // ORDER = minimum degree
    const auto tf1 = std::chrono::steady_clock::now();
    double factor_seconds = std::chrono::duration<double>(tf1 - tf0).count();
    double update_seconds = 0.0;
    double solve_seconds = 0.0;

    XorShift64 rng(0x51A7E11ULL);
    double max_rel_res = 0.0;
    int rank_updates = 0;
    const int ROUNDS = 20;
    for (int it = 0; it < ROUNDS; ++it) {
        // Exercise the low-overhead rank-1 local coupling update path on a
        // rotating single diagonal component; every update is a positive
        // semidefinite rank-1 addition so the system stays SPD.
        if (it % 4 == 0) {
            int node = MAIN_BASE + (it * 997 + 13) % NG;
            double alpha = 1e-5 * static_cast<double>(it + 1);
            const auto tu0 = std::chrono::steady_clock::now();
            eng.rank1_update(alpha, std::vector<std::pair<int, double>>{{node, 1.0}});
            const auto tu1 = std::chrono::steady_clock::now();
            update_seconds += std::chrono::duration<double>(tu1 - tu0).count();
            ++rank_updates;
        }
        std::vector<double> b(static_cast<size_t>(n));
        for (int i = 0; i < n; ++i) b[i] = rng.uniform_pm1();
        std::vector<double> x;
        double rr = 0.0;
        const auto ts0 = std::chrono::steady_clock::now();
        bool ok = eng.solve(b, x, rr);
        const auto ts1 = std::chrono::steady_clock::now();
        solve_seconds += std::chrono::duration<double>(ts1 - ts0).count();
        if (!ok) {
            std::cout << "{\"op\":\"bench\",\"ok\":false,\"reason\":\"SINGULAR\"}\n";
            return 1;
        }
        max_rel_res = std::max(max_rel_res, rr);
    }

    const auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    long rss_kb = peak_rss_kib();
    double rss_mib = (rss_kb >= 0) ? static_cast<double>(rss_kb) / 1024.0 : -1.0;

    const Stats& lst = eng.last_stats;
    bool ok = (n >= 25000) && fst.spd && lst.spd &&
              lst.pos == n && lst.zero == 0 && lst.neg == 0 &&
              max_rel_res <= 1e-11 && seconds <= 0.70 &&
              (rss_mib < 0.0 || rss_mib <= 80.0);

    std::cout << "{\"op\":\"bench\",\"ok\":" << (ok ? "true" : "false")
              << ",\"n\":" << n
              << ",\"star_points\":" << star
              << ",\"nnz_upper\":" << eng.U.size()
              << ",\"nnz_l\":" << lst.nnz_l
              << ",\"fill_ratio\":" << fmt_num(lst.fill_ratio)
              << ",\"pos\":" << lst.pos << ",\"zero\":" << lst.zero
              << ",\"neg\":" << lst.neg << ",\"spd\":" << (lst.spd ? "true" : "false")
              << ",\"factor_nnz_l\":" << fst.nnz_l
              << ",\"solves\":" << ROUNDS
              << ",\"rank1_updates\":" << rank_updates
              << ",\"factor_seconds\":" << fmt_num(factor_seconds)
              << ",\"update_seconds\":" << fmt_num(update_seconds)
              << ",\"solve_seconds\":" << fmt_num(solve_seconds)
              << ",\"max_rel_res\":" << fmt_num(max_rel_res)
              << ",\"seconds\":" << fmt_num(seconds)
              << ",\"peak_rss_kb\":" << rss_kb
              << ",\"peak_rss_mib\":" << fmt_num(rss_mib)
              << ",\"peak_rss_mb\":" << fmt_num(rss_mib)
              << ",\"rss_mib\":" << fmt_num(rss_mib)
              << ",\"mem_limit_mib\":80}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
        if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
        std::cerr << "usage: cholldl run <case.txt> | bench\n";
        return 2;
    } catch (const std::bad_alloc&) {
        std::cout << "{\"error\":\"OOM\"}\n";
        return 1;
    } catch (const std::exception&) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
}

