#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>
#include <sys/resource.h>

using Vec = std::vector<double>;
constexpr double infinity = std::numeric_limits<double>::infinity();
constexpr double tolerance = 1e-7;

struct Entry {
    int row, col;
    double value;
};

struct Sparse {
    int rows, cols;
    std::vector<int> start, index;
    Vec value;

    Sparse() : rows(0), cols(0), start(1, 0) {}

    Sparse(int rows, int cols, std::vector<Entry> entries)
        : rows(rows), cols(cols), start(static_cast<std::size_t>(rows) + 1) {
        std::stable_sort(entries.begin(), entries.end(), [](auto a, auto b) {
            return a.row < b.row || (a.row == b.row && a.col < b.col);
        });
        for (std::size_t k = 0; k < entries.size();) {
            Entry first = entries[k++];
            long double sum = first.value;
            while (k < entries.size() && entries[k].row == first.row &&
                   entries[k].col == first.col) {
                sum += entries[k++].value;
            }
            if (!std::isfinite(static_cast<double>(sum))) {
                throw std::runtime_error("coefficient sum out of range");
            }
            if (sum == 0) continue;
            ++start[first.row + 1];
            index.push_back(first.col);
            value.push_back(static_cast<double>(sum));
        }
        std::partial_sum(start.begin(), start.end(), start.begin());
    }

    Sparse transpose() const {
        std::vector<Entry> entries;
        entries.reserve(value.size());
        for (int r = 0; r < rows; ++r) {
            for (int k = start[r]; k < start[r + 1]; ++k) {
                entries.push_back({index[k], r, value[k]});
            }
        }
        return Sparse(cols, rows, std::move(entries));
    }

    template<class Sum = double>
    Sum dot(int row, const Vec& x) const {
        Sum sum = 0;
        for (int k = start[row]; k < start[row + 1]; ++k) {
            sum += static_cast<Sum>(value[k]) * x[index[k]];
        }
        return sum;
    }

    void multiply(const Vec& x, Vec& out) const {
        for (int r = 0; r < rows; ++r) out[r] = dot(r, x);
    }

    void multiply_add(const Vec& x, Vec& out) const {
        for (int r = 0; r < rows; ++r) out[r] += dot(r, x);
    }
};

struct Problem {
    int n, m;
    Sparse p, a, at;

    Problem(int n, int m, std::vector<Entry> upper, std::vector<Entry> constraints)
        : n(n), m(m), p(n, n, symmetric(std::move(upper))),
          a(m, n, std::move(constraints)), at(a.transpose()) {}

    static std::vector<Entry> symmetric(std::vector<Entry> upper) {
        const auto size = upper.size();
        for (std::size_t k = 0; k < size; ++k) {
            const auto entry = upper[k];
            if (entry.row != entry.col) upper.push_back({entry.col, entry.row, entry.value});
        }
        return upper;
    }
};

struct Data {
    Vec q, lower, upper;
};

struct Input {
    Problem problem;
    std::vector<Data> data;
};

std::string token(std::istream& in) {
    std::string result;
    if (!(in >> result)) throw std::runtime_error("unexpected end of input");
    return result;
}

int integer(std::istream& in, int low, int high) {
    const auto s = token(in);
    int value = 0;
    const auto result = std::from_chars(s.data(), s.data() + s.size(), value);
    if (result.ec != std::errc{} || result.ptr != s.data() + s.size() ||
        value < low || value > high) throw std::runtime_error("integer out of range");
    return value;
}

double number(std::istream& in, bool bound = false) {
    const auto s = token(in);
    if (bound && (s == "-inf" || s == "inf" || s == "+inf")) {
        return s[0] == '-' ? -infinity : infinity;
    }
    char* end = nullptr;
    const double value = std::strtod(s.c_str(), &end);
    if (end != s.c_str() + s.size() || !std::isfinite(value) ||
        s.find_first_of("xXpP") != std::string::npos) {
        throw std::runtime_error("expected a finite decimal coefficient or a permitted bound");
    }
    return value;
}

std::vector<Entry> triples(std::istream& in, int rows, int cols, int size, bool upper) {
    std::vector<Entry> entries;
    entries.reserve(size);
    for (int k = 0; k < size; ++k) {
        const int row = integer(in, 0, rows - 1);
        const int col = integer(in, upper ? row : 0, cols - 1);
        entries.push_back({row, col, number(in)});
    }
    return entries;
}

Data vectors(std::istream& in, int n, int m) {
    Data data{Vec(n), Vec(m), Vec(m)};
    for (auto& v : data.q) v = number(in);
    for (auto& v : data.lower) v = number(in, true);
    for (auto& v : data.upper) v = number(in, true);
    for (int r = 0; r < m; ++r) {
        if (data.lower[r] > data.upper[r] || data.lower[r] == infinity ||
            data.upper[r] == -infinity) throw std::runtime_error("invalid bound interval");
    }
    return data;
}

Input read_input(std::istream& in) {
    const int n = integer(in, 1, 1000000);
    const int m = integer(in, 0, 1000000);
    const int np = integer(in, 0, 10000000);
    const int na = integer(in, 0, 10000000);
    auto p = triples(in, n, n, np, true);
    auto a = triples(in, m, n, na, false);
    std::vector<Data> data{vectors(in, n, m)};
    std::string trailer;
    if (in >> trailer) {
        if (trailer != "updates") throw std::runtime_error("expected updates trailer");
        const int count = integer(in, 0, 10000);
        for (int k = 0; k < count; ++k) data.push_back(vectors(in, n, m));
        if (in >> trailer) throw std::runtime_error("unexpected trailing input");
    }
    return {Problem(n, m, std::move(p), std::move(a)), std::move(data)};
}

struct Result {
    std::string status = "MAX_ITER";
    Vec x, z, y, certificate;
    double primal = 0, dual = 0, complement = 0, objective = 0;
    int iterations = 0;
};

struct Counts {
    int factorizations = 0, symbolic = 0, warm_reuses = 0;
};

void assess(const Problem& problem, const Data& data, Result& result) {
    long double primal = 0, dual = 0, complem = 0, objective = 0;
    for (int r = 0; r < problem.m; ++r) {
        const double y = result.y[r], z = result.z[r];
        const auto ax = problem.a.dot<long double>(r, result.x);
        primal = std::max(primal, std::abs(ax - z));
        if (y != 0) {
            const auto bound = y > 0 ? data.upper[r] : data.lower[r];
            complem = std::max(complem, std::abs(y * (static_cast<long double>(z) - bound)));
        }
    }
    for (int i = 0; i < problem.n; ++i) {
        const auto px = problem.p.dot<long double>(i, result.x);
        const auto aty = problem.at.dot<long double>(i, result.y);
        dual = std::max(dual, std::abs(px + data.q[i] + aty));
        objective += result.x[i] * (0.5L * px + data.q[i]);
    }
    result.primal = static_cast<double>(primal);
    result.dual = static_cast<double>(dual);
    result.complement = static_cast<double>(complem);
    result.objective = static_cast<double>(objective);
}

// Sparse LDL^T factorization without pivoting for the symmetric positive
// definite system matrix M = P + sigma*I + A' diag(rho) A. The symbolic
// pattern depends only on the sparsity of P and A, so it is computed once
// and reused for every numeric refactorization.
struct Ldl {
    int n = 0;
    bool have_symbolic = false;
    std::vector<int> parent;
    std::vector<std::vector<int>> children;
    std::vector<int> Lp, Li, Rp, Rj;
    Vec Lx, d;

    // rows: lower triangle of M by rows (row k holds columns i <= k).
    // cols: lower triangle of M by columns (column k holds rows i >= k).
    void symbolic(const Sparse& rows, const Sparse& cols) {
        n = rows.rows;
        parent.assign(n, -1);
        std::vector<int> ancestor(n, -1);
        for (int k = 0; k < n; ++k) {
            for (int p = rows.start[k]; p < rows.start[k + 1]; ++p) {
                int i = rows.index[p];
                if (i >= k) continue;
                while (ancestor[i] != -1 && ancestor[i] != k) {
                    const int next = ancestor[i];
                    ancestor[i] = k;
                    i = next;
                }
                if (ancestor[i] == -1) {
                    ancestor[i] = k;
                    parent[i] = k;
                }
            }
        }
        children.assign(n, {});
        for (int i = 0; i < n; ++i) {
            if (parent[i] != -1) children[parent[i]].push_back(i);
        }
        std::vector<std::vector<int>> patterns(static_cast<std::size_t>(n));
        std::vector<int> flag(n, -1);
        Lp.assign(static_cast<std::size_t>(n) + 1, 0);
        for (int k = 0; k < n; ++k) {
            auto& pat = patterns[k];
            for (int p = cols.start[k]; p < cols.start[k + 1]; ++p) {
                const int i = cols.index[p];
                if (i > k && flag[i] != k) {
                    flag[i] = k;
                    pat.push_back(i);
                }
            }
            for (const int child : children[k]) {
                for (const int i : patterns[child]) {
                    if (i > k && flag[i] != k) {
                        flag[i] = k;
                        pat.push_back(i);
                    }
                }
            }
            std::sort(pat.begin(), pat.end());
            Lp[k + 1] = Lp[k] + static_cast<int>(pat.size());
        }
        Li.assign(Lp[n], 0);
        for (int k = 0; k < n; ++k) {
            std::copy(patterns[k].begin(), patterns[k].end(), Li.begin() + Lp[k]);
        }
        Rp.assign(static_cast<std::size_t>(n) + 1, 0);
        for (int j = 0; j < n; ++j) {
            for (int p = Lp[j]; p < Lp[j + 1]; ++p) ++Rp[Li[p] + 1];
        }
        std::partial_sum(Rp.begin(), Rp.end(), Rp.begin());
        Rj.assign(Rp[n], 0);
        std::vector<int> pos(Rp.begin(), Rp.end() - 1);
        for (int j = 0; j < n; ++j) {
            for (int p = Lp[j]; p < Lp[j + 1]; ++p) Rj[pos[Li[p]]++] = j;
        }
        have_symbolic = true;
    }

    bool numeric(const Sparse& cols) {
        Lx.assign(Li.size(), 0.0);
        d.assign(n, 0.0);
        Vec w(n, 0.0);
        for (int k = 0; k < n; ++k) {
            for (int p = cols.start[k]; p < cols.start[k + 1]; ++p) {
                const int i = cols.index[p];
                if (i >= k) w[i] = cols.value[p];
            }
            for (int r = Rp[k]; r < Rp[k + 1]; ++r) {
                const int j = Rj[r];
                double lkj = 0;
                for (int p = Lp[j]; p < Lp[j + 1]; ++p) {
                    if (Li[p] == k) {
                        lkj = Lx[p];
                        break;
                    }
                }
                const double dj = d[j];
                w[k] -= lkj * lkj * dj;
                const double f = lkj * dj;
                for (int p = Lp[j]; p < Lp[j + 1]; ++p) {
                    const int i = Li[p];
                    if (i > k) w[i] -= f * Lx[p];
                }
            }
            const double dk = w[k];
            if (!(dk > 0)) return false;
            d[k] = dk;
            const double inv = 1.0 / dk;
            for (int p = Lp[k]; p < Lp[k + 1]; ++p) {
                Lx[p] = w[Li[p]] * inv;
                w[Li[p]] = 0;
            }
            w[k] = 0;
        }
        return true;
    }

    void solve(Vec& b) const {
        for (int k = 0; k < n; ++k) {
            const double bk = b[k];
            for (int p = Lp[k]; p < Lp[k + 1]; ++p) b[Li[p]] -= Lx[p] * bk;
        }
        for (int k = 0; k < n; ++k) b[k] /= d[k];
        for (int k = n; k-- > 0;) {
            double s = b[k];
            for (int p = Lp[k]; p < Lp[k + 1]; ++p) s -= Lx[p] * b[Li[p]];
            b[k] = s;
        }
    }
};

// OSQP-style ADMM with Ruiz equilibration. The problem is scaled once per
// solver (P and A are shared across a sequence), so later solves reuse the
// symbolic analysis, the numeric factorization and the previous iterate.
class Solver {
    const Problem& problem;
    Sparse ps, as, ast;
    Ldl ldl;
    Vec D, E, mult, rho, qbar, lbar, ubar, xbar, ybar, zbar;
    double c = 1, rho_bar = 1;
    bool prepared = false, factor_valid = false, have_state = false;

    static constexpr double sigma = 1e-6;
    static constexpr int check_interval = 25;
    static constexpr int max_iter = 5000;
    double alpha_ = 1.7;
    bool adapt_ = true;

    void prepare(const Data& data) {
        const int n = problem.n, m = problem.m;
        D.assign(n, 1.0);
        E.assign(m, 1.0);
        ps = problem.p;
        as = problem.a;
        for (int it = 0; it < 10; ++it) {
            Vec colnorm(n, 0.0);
            for (int r = 0; r < n; ++r) {
                for (int k = ps.start[r]; k < ps.start[r + 1]; ++k) {
                    colnorm[ps.index[k]] =
                        std::max(colnorm[ps.index[k]], std::abs(ps.value[k]));
                }
            }
            for (int r = 0; r < m; ++r) {
                for (int k = as.start[r]; k < as.start[r + 1]; ++k) {
                    colnorm[as.index[k]] =
                        std::max(colnorm[as.index[k]], std::abs(as.value[k]));
                }
            }
            Vec scol(n, 1.0);
            for (int i = 0; i < n; ++i) {
                if (colnorm[i] > 0) scol[i] = 1.0 / std::sqrt(colnorm[i]);
            }
            for (int r = 0; r < n; ++r) {
                const double sr = scol[r];
                for (int k = ps.start[r]; k < ps.start[r + 1]; ++k) {
                    ps.value[k] *= sr * scol[ps.index[k]];
                }
            }
            for (int r = 0; r < m; ++r) {
                for (int k = as.start[r]; k < as.start[r + 1]; ++k) {
                    as.value[k] *= scol[as.index[k]];
                }
            }
            for (int i = 0; i < n; ++i) D[i] *= scol[i];
            for (int r = 0; r < m; ++r) {
                double norm = 0;
                for (int k = as.start[r]; k < as.start[r + 1]; ++k) {
                    norm = std::max(norm, std::abs(as.value[k]));
                }
                if (norm > 0) {
                    const double s = 1.0 / std::sqrt(norm);
                    for (int k = as.start[r]; k < as.start[r + 1]; ++k) as.value[k] *= s;
                    E[r] *= s;
                }
            }
        }
        // Cost scaling is a single step after the equilibration loop.
        double normq = 0, meanp = 0;
        Vec newcolp(n, 0.0);
        for (int r = 0; r < n; ++r) {
            for (int k = ps.start[r]; k < ps.start[r + 1]; ++k) {
                newcolp[ps.index[k]] =
                    std::max(newcolp[ps.index[k]], std::abs(ps.value[k]));
            }
        }
        for (int i = 0; i < n; ++i) {
            normq = std::max(normq, std::abs(D[i] * data.q[i]));
            meanp += newcolp[i];
        }
        meanp /= n;
        const double denom = std::max(meanp, normq);
        if (denom > 0) {
            c = 1.0 / denom;
            for (auto& v : ps.value) v *= c;
        }
        ast = as.transpose();
        prepared = true;
    }

    void factorize() {
        const int n = problem.n, m = problem.m;
        std::vector<Entry> lower;
        for (int r = 0; r < n; ++r) {
            for (int k = ps.start[r]; k < ps.start[r + 1]; ++k) {
                const int i = ps.index[k];
                if (i <= r) lower.push_back({r, i, ps.value[k]});
            }
        }
        for (int i = 0; i < n; ++i) lower.push_back({i, i, sigma});
        for (int r = 0; r < m; ++r) {
            const int begin = as.start[r], end = as.start[r + 1];
            const double w = rho[r];
            for (int k1 = begin; k1 < end; ++k1) {
                for (int k2 = k1; k2 < end; ++k2) {
                    const int i1 = as.index[k1], i2 = as.index[k2];
                    const double v = w * as.value[k1] * as.value[k2];
                    if (i1 <= i2) lower.push_back({i2, i1, v});
                    else lower.push_back({i1, i2, v});
                }
            }
        }
        std::vector<Entry> swapped;
        swapped.reserve(lower.size());
        for (const auto& e : lower) swapped.push_back({e.col, e.row, e.value});
        Sparse cols(n, n, std::move(swapped));
        if (!ldl.have_symbolic) {
            Sparse rows(n, n, std::move(lower));
            ldl.symbolic(rows, cols);
            ++counts.symbolic;
        }
        if (!ldl.numeric(cols)) throw std::runtime_error("singular quadratic system");
        ++counts.factorizations;
        factor_valid = true;
    }

    void reset_state() {
        std::fill(xbar.begin(), xbar.end(), 0.0);
        std::fill(ybar.begin(), ybar.end(), 0.0);
        std::fill(zbar.begin(), zbar.end(), 0.0);
    }

public:
    Counts counts;
    explicit Solver(const Problem& problem) : problem(problem) {}

    Result solve(const Data& data) {
        if (!prepared) prepare(data);
        const int n = problem.n, m = problem.m;
        qbar.assign(n, 0);
        for (int i = 0; i < n; ++i) qbar[i] = c * D[i] * data.q[i];
        lbar.assign(m, 0);
        ubar.assign(m, 0);
        Vec mu(m);
        for (int r = 0; r < m; ++r) {
            lbar[r] = E[r] * data.lower[r];
            ubar[r] = E[r] * data.upper[r];
            const bool lo = std::isfinite(data.lower[r]);
            const bool hi = std::isfinite(data.upper[r]);
            mu[r] = (lo && hi && data.lower[r] == data.upper[r]) ? 1000.0
                    : (!lo && !hi) ? 1e-3 : 1.0;
        }
        if (!factor_valid || mu != mult) {
            mult = mu;
            rho.assign(m, 0);
            for (int r = 0; r < m; ++r) rho[r] = rho_bar * mult[r];
            factorize();
        } else {
            ++counts.warm_reuses;
        }
        if (!have_state) {
            xbar.assign(n, 0);
            ybar.assign(m, 0);
            zbar.assign(m, 0);
            for (int r = 0; r < m; ++r) zbar[r] = std::clamp(0.0, lbar[r], ubar[r]);
            have_state = true;
        }
        Vec v(m), xi(n), axh(m);
        Vec x(n), y(m), z(m), dx(n), axs(m), ad(m), px(n), aty(n), rd(n);
        Vec pdx(n), atv(n), dxbar, dybar;
        Result result;
        int iter = 0;
        for (iter = 1; iter <= max_iter; ++iter) {
            for (int r = 0; r < m; ++r) v[r] = rho[r] * zbar[r] - ybar[r];
            for (int i = 0; i < n; ++i) xi[i] = sigma * xbar[i] - qbar[i];
            ast.multiply_add(v, xi);
            ldl.solve(xi);
            as.multiply(xi, axh);
            const bool check = iter % check_interval == 0;
            if (check) {
                dxbar.assign(n, 0);
                dybar.assign(m, 0);
            }
            for (int i = 0; i < n; ++i) {
                const double xn = alpha_ * xi[i] + (1 - alpha_) * xbar[i];
                if (check) dxbar[i] = xn - xbar[i];
                xbar[i] = xn;
            }
            for (int r = 0; r < m; ++r) {
                const double ur = alpha_ * axh[r] + (1 - alpha_) * zbar[r];
                const double wr = ur + ybar[r] / rho[r];
                const double zn = std::clamp(wr, lbar[r], ubar[r]);
                // rho*(w - z) is exactly zero when w lies inside the bounds,
                // so inactive rows carry no rounding-noise multipliers.
                const double yn = rho[r] * (wr - zn);
                if (check) dybar[r] = yn - ybar[r];
                ybar[r] = yn;
                zbar[r] = zn;
            }
            if (!check) continue;

            for (int i = 0; i < n; ++i) x[i] = D[i] * xbar[i];
            for (int r = 0; r < m; ++r) y[r] = E[r] * ybar[r] / c;
            as.multiply(xbar, axs);
            double pr = 0;
            for (int r = 0; r < m; ++r) {
                const double a = axs[r] / E[r];
                double zr;
                if (y[r] > 0) zr = data.upper[r];
                else if (y[r] < 0) zr = data.lower[r];
                else zr = std::clamp(a, data.lower[r], data.upper[r]);
                z[r] = zr;
                pr = std::max(pr, std::abs(a - zr));
            }
            problem.p.multiply(x, px);
            problem.at.multiply(y, aty);
            double dr = 0;
            for (int i = 0; i < n; ++i) {
                rd[i] = px[i] + data.q[i] + aty[i];
                dr = std::max(dr, std::abs(rd[i]));
            }
            result.primal = pr;
            result.dual = dr;
            if (std::max(pr, dr) <= 0.9 * tolerance) {
                result.status = "SOLVED";
                result.x = x;
                result.z = z;
                result.y = y;
                result.iterations = iter;
                assess(problem, data, result);
                break;
            }
            // Norms for the adaptive penalty update, computed before the
            // certificate checks overwrite the workspaces.
            double nrp = 0, m1 = 0, nrd = 0, m2 = 0;
            for (int r = 0; r < m; ++r) {
                nrp = std::max(nrp, std::abs(axs[r] - zbar[r]));
                m1 = std::max(m1, std::max(std::abs(axs[r]), std::abs(zbar[r])));
            }
            for (int i = 0; i < n; ++i) {
                const double s = c * D[i];
                nrd = std::max(nrd, s * std::abs(rd[i]));
                m2 = std::max(m2, std::max(s * std::abs(px[i]),
                                           std::max(std::abs(qbar[i]), s * std::abs(aty[i]))));
            }
            // Primal infeasibility: the dual increment tends to a certificate.
            double normv = 0;
            for (int r = 0; r < m; ++r) {
                v[r] = E[r] * dybar[r] / c;
                normv = std::max(normv, std::abs(v[r]));
            }
            if (normv >= 1e-9) {
                problem.at.multiply(v, atv);
                double na = 0;
                for (int i = 0; i < n; ++i) na = std::max(na, std::abs(atv[i]));
                long double support = 0;
                for (int r = 0; r < m; ++r) {
                    if (v[r] > 0 && data.upper[r] < infinity) {
                        support += data.upper[r] * v[r];
                    } else if (v[r] < 0 && data.lower[r] > -infinity) {
                        support += data.lower[r] * v[r];
                    }
                }
                if (na <= 1e-9 * normv && support <= -1e-9 * normv) {
                    result.status = "PRIMAL_INFEASIBLE";
                    result.certificate = v;
                    for (auto& t : result.certificate) t /= normv;
                    result.iterations = iter;
                    reset_state();
                    break;
                }
            }
            // Dual infeasibility: the primal increment tends to a certificate.
            double normd = 0;
            for (int i = 0; i < n; ++i) {
                dx[i] = D[i] * dxbar[i];
                normd = std::max(normd, std::abs(dx[i]));
            }
            if (normd >= 1e-9) {
                problem.p.multiply(dx, pdx);
                double np = 0;
                for (int i = 0; i < n; ++i) np = std::max(np, std::abs(pdx[i]));
                long double qs = 0;
                for (int i = 0; i < n; ++i) {
                    qs += static_cast<long double>(data.q[i]) * dx[i];
                }
                bool ok = np <= 1e-9 * normd && qs <= -1e-9 * normd;
                if (ok) {
                    problem.a.multiply(dx, ad);
                    const double tol = 1e-9 * normd;
                    for (int r = 0; r < m && ok; ++r) {
                        const double a = ad[r];
                        const bool lo = data.lower[r] > -infinity;
                        const bool hi = data.upper[r] < infinity;
                        if (lo && hi) ok = std::abs(a) <= tol;
                        else if (lo) ok = a >= -tol;
                        else if (hi) ok = a <= tol;
                    }
                }
                if (ok) {
                    result.status = "DUAL_INFEASIBLE";
                    result.certificate = dx;
                    for (auto& t : result.certificate) t /= normd;
                    result.iterations = iter;
                    reset_state();
                    break;
                }
            }
            if (nrp > 0 && nrd > 0 && m1 > 0 && m2 > 0) {
                const double ratio = (nrp / m1) / (nrd / m2);
                if (adapt_ && (ratio > 25 || ratio < 1.0 / 25)) {
                    const double nb = std::clamp(rho_bar * std::sqrt(ratio), 1e-7, 1e7);
                    if (nb != rho_bar) {
                        rho_bar = nb;
                        for (int r = 0; r < m; ++r) rho[r] = rho_bar * mult[r];
                        factorize();
                    }
                }
            }
        }
        if (result.status == "MAX_ITER") result.iterations = max_iter;
        return result;
    }
};

void json_number(double value) {
    if (std::isfinite(value)) std::cout << value;
    else std::cout << "null";
}

void json_vector(const Vec& v) {
    std::cout << '[';
    const char* separator = "";
    for (const auto x : v) {
        std::cout << separator;
        json_number(x);
        separator = ",";
    }
    std::cout << ']';
}

void print_result(const Result& result) {
    std::cout << "{\"status\":\"" << result.status << "\",\"iterations\":" << result.iterations;
    if (result.status == "SOLVED") {
        std::cout << ",\"x\":";
        json_vector(result.x);
        std::cout << ",\"z\":";
        json_vector(result.z);
        std::cout << ",\"y\":";
        json_vector(result.y);
        std::cout << ",\"objective\":";
        json_number(result.objective);
        std::cout << ",\"primal_residual\":";
        json_number(result.primal);
        std::cout << ",\"dual_residual\":";
        json_number(result.dual);
        std::cout << ",\"complementarity\":";
        json_number(result.complement);
    } else if (!result.certificate.empty()) {
        std::cout << ",\"certificate\":";
        json_vector(result.certificate);
    }
    std::cout << '}';
}

void print_counts(const Counts& counts) {
    std::cout << ",\"factorizations\":" << counts.factorizations
              << ",\"symbolic_analyses\":" << counts.symbolic
              << ",\"warm_reuses\":" << counts.warm_reuses;
}

void run_file(const std::string& path) {
    std::ifstream stream(path);
    if (!stream) throw std::runtime_error("cannot open problem");
    const auto input = read_input(stream);
    Solver solver(input.problem);
    if (input.data.size() == 1) {
        print_result(solver.solve(input.data.front()));
        std::cout << '\n';
        return;
    }
    std::cout << "{\"solutions\":[";
    for (std::size_t k = 0; k < input.data.size(); ++k) {
        if (k) std::cout << ',';
        print_result(solver.solve(input.data[k]));
    }
    std::cout << ']';
    print_counts(solver.counts);
    std::cout << "}\n";
}

double asset_scale(int i) {
    return std::ldexp(1.0, i % 11 - 5);
}

double row_scale(int row) {
    return std::ldexp(1.0, row % 7 - 3);
}

Problem benchmark_problem() {
    constexpr int n = 4000, m = 6000;
    std::vector<Entry> p, a;
    for (int i = 0; i < n; ++i) {
        p.push_back({i, i, (4 + i % 3) * asset_scale(i) * asset_scale(i)});
        if (i + 1 < n) {
            p.push_back({i, i + 1, -0.5 * asset_scale(i) * asset_scale(i + 1)});
        }
        a.push_back({i, i, row_scale(i) * asset_scale(i)});
    }
    for (int row = n; row < m; ++row) {
        const int i = 4 * ((row - n) % 1000) + (row >= 5000 ? 2 : 0);
        a.push_back({row, i, row_scale(row) * asset_scale(i)});
        a.push_back({row, i + 1, (row < 5000 ? 1 : -1) * row_scale(row) * asset_scale(i + 1)});
    }
    return Problem(n, m, std::move(p), std::move(a));
}

Data benchmark_data(const Problem& problem, int step) {
    Vec x(problem.n), y(problem.m);
    Data data{Vec(problem.n), Vec(problem.m), Vec(problem.m)};
    for (int i = 0; i < problem.n; ++i) {
        x[i] = ((7 * i + 3 * step) % 37 - 18) / (32 * asset_scale(i));
    }
    for (int r = 0; r < problem.m; ++r) {
        const auto activity = problem.a.dot(r, x);
        const auto unit = row_scale(r);
        data.lower[r] = activity - unit;
        data.upper[r] = activity + unit;
        const auto weight = (0.5 + ((r + step) % 7) / 16.0) / unit;
        if (r >= 4000 && r < 5000) {
            data.lower[r] = data.upper[r] = activity;
            y[r] = (r % 2 == 0 ? weight : -weight);
        } else if ((r < 4000 && r % 4 == 0) || (r >= 5000 && r % 3 == 0)) {
            if ((r + step / 3) % 2 == 0) {
                data.upper[r] = activity;
                y[r] = weight;
                if (r >= 5000) data.lower[r] = -infinity;
            } else {
                data.lower[r] = activity;
                y[r] = -weight;
                if (r >= 5000) data.upper[r] = infinity;
            }
        } else if (r < 4000 && r % 4 == 2 && (5000 + r / 4) % 3 != 0) {
            data.lower[r] = activity;
            y[r] = -weight;
        }
    }
    for (int i = 0; i < problem.n; ++i) {
        data.q[i] = -problem.p.dot(i, x) - problem.at.dot(i, y);
    }
    return data;
}

long long peak_rss() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot measure memory");
#ifdef __APPLE__
    return usage.ru_maxrss;
#else
    return 1024LL * usage.ru_maxrss;
#endif
}

void benchmark() {
    const auto start = std::chrono::steady_clock::now();
    const auto problem = benchmark_problem();
    Solver solver(problem);
    double primal = 0, dual = 0, complement = 0;
    int solved = 0, iterations = 0;
    for (int step = 0; step <= 10; ++step) {
        const auto result = solver.solve(benchmark_data(problem, step));
        solved += result.status == "SOLVED";
        primal = std::max(primal, result.primal);
        dual = std::max(dual, result.dual);
        complement = std::max(complement, result.complement);
        iterations += result.iterations;
    }
    const double seconds = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - start).count();
    std::cout << "{\"status\":\"" << (solved == 11 ? "SOLVED" : "INCOMPLETE")
              << "\",\"n\":" << problem.n << ",\"m\":" << problem.m
              << ",\"solves\":11,\"solved\":" << solved << ",\"iterations\":" << iterations
              << ",\"primal_residual\":";
    json_number(primal);
    std::cout << ",\"dual_residual\":";
    json_number(dual);
    std::cout << ",\"complementarity\":";
    json_number(complement);
    std::cout << ",\"seconds\":" << seconds << ",\"peak_rss_bytes\":" << peak_rss();
    print_counts(solver.counts);
    std::cout << "}\n";
}

int main(int argc, char** argv) {
    try {
        std::cout << std::setprecision(17);
        if (argc == 3 && std::string(argv[1]) == "run") run_file(argv[2]);
        else if (argc == 2 && std::string(argv[1]) == "bench") benchmark();
        else throw std::runtime_error("usage: admmqp run <qp.txt> | admmqp bench");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "admmqp: " << error.what() << '\n';
        return 2;
    }
}
