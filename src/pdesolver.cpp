// pdesolver — zero-dependency 2D anisotropic convection-diffusion-reaction
// solver with second-order Crank-Nicolson time stepping, second-order
// Dirichlet/Neumann/Robin boundary closures (including corners), a sparse
// CSR BiCGSTAB linear solver and strict protocol/error handling.
//
// Build: c++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -o pdesolver src/pdesolver.cpp

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cerrno>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <vector>

namespace pdesolver {

constexpr double PI = 3.14159265358979323846;

// Linear solver accuracy gate (documented bench threshold is 1e-10; the
// internal target is tighter so mass drift stays negligible).
constexpr double SOLVER_RTOL = 1.0e-14;
constexpr int SOLVER_MAXIT = 4000;

uint64_t fnv1a64(const std::string& s) {
    uint64_t h = 14695981039346656037ULL;
    for (unsigned char c : s) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    return h;
}

std::string hex64(uint64_t v) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}

size_t getPeakRssBytes() {
    struct rusage ru {};
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#ifdef __APPLE__
    return static_cast<size_t>(ru.ru_maxrss);  // macOS: bytes
#else
    return static_cast<size_t>(ru.ru_maxrss) * 1024ULL;  // Linux: KiB
#endif
}

void printInvalid() { std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n"; }

// ---------------------------------------------------------------------------
// Minimal strict parser for a flat JSON object whose values are strings or
// numbers only (the configuration protocol has no nested objects/arrays).
// Duplicate keys are rejected and every number must be finite.
// ---------------------------------------------------------------------------
struct JVal {
    enum Type { Null, Num, Str } type = Null;
    double num = 0.0;
    bool is_int = false;
    int64_t iv = 0;
    std::string str;
};

bool parseFlatJsonObj(const std::string& s, std::map<std::string, JVal>& out) {
    size_t pos = 0;
    auto skipWs = [&]() {
        while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t' || s[pos] == '\r' || s[pos] == '\n')) ++pos;
    };
    auto parseStr = [&](std::string& dst) -> bool {
        if (pos >= s.size() || s[pos] != '"') return false;
        ++pos;
        dst.clear();
        while (pos < s.size()) {
            char c = s[pos++];
            if (c == '"') return true;
            if (static_cast<unsigned char>(c) < 0x20) return false;
            if (c == '\\') {
                if (pos >= s.size()) return false;
                char e = s[pos++];
                if (e == '"' || e == '\\' || e == '/') dst.push_back(e);
                else if (e == 'n') dst.push_back('\n');
                else if (e == 't') dst.push_back('\t');
                else return false;
            } else {
                dst.push_back(c);
            }
        }
        return false;
    };

    skipWs();
    if (pos >= s.size() || s[pos] != '{') return false;
    ++pos;
    skipWs();
    if (pos < s.size() && s[pos] == '}') { ++pos; skipWs(); return pos == s.size(); }
    while (pos < s.size()) {
        skipWs();
        std::string key;
        if (!parseStr(key)) return false;
        skipWs();
        if (pos >= s.size() || s[pos] != ':') return false;
        ++pos;
        skipWs();
        if (pos >= s.size()) return false;
        JVal v;
        if (s[pos] == '"') {
            v.type = JVal::Str;
            if (!parseStr(v.str)) return false;
        } else if (s[pos] == '-' || (s[pos] >= '0' && s[pos] <= '9')) {
            size_t start = pos;
            if (s[pos] == '-') ++pos;
            if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return false;
            if (s[pos] == '0' && pos + 1 < s.size() && s[pos + 1] >= '0' && s[pos + 1] <= '9') return false;
            while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
            bool flt = false;
            if (pos < s.size() && s[pos] == '.') {
                flt = true; ++pos;
                if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return false;
                while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
            }
            if (pos < s.size() && (s[pos] == 'e' || s[pos] == 'E')) {
                flt = true; ++pos;
                if (pos < s.size() && (s[pos] == '+' || s[pos] == '-')) ++pos;
                if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return false;
                while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
            }
            std::string tok = s.substr(start, pos - start);
            v.type = JVal::Num;
            v.num = std::strtod(tok.c_str(), nullptr);
            if (!std::isfinite(v.num)) return false;
            if (!flt) {
                v.is_int = true;
                errno = 0;
                char* endp = nullptr;
                long long ivv = std::strtoll(tok.c_str(), &endp, 10);
                if (errno != 0 || endp != tok.c_str() + tok.size()) return false;
                v.iv = static_cast<int64_t>(ivv);
            }
        } else {
            return false;  // true/false/null, arrays, objects are not allowed
        }
        if (out.count(key)) return false;  // duplicate key
        out[key] = std::move(v);
        skipWs();
        if (pos >= s.size()) return false;
        if (s[pos] == '}') { ++pos; skipWs(); return pos == s.size(); }
        if (s[pos] != ',') return false;
        ++pos;
    }
    return false;
}

// ---------------------------------------------------------------------------
// Problem configuration protocol (see README.md)
// ---------------------------------------------------------------------------
enum class CaseKind { MmsDirichlet, MmsMixed, NeumannConserve, StiffAniso };

struct Config {
    CaseKind kind = CaseKind::MmsDirichlet;
    std::string case_name;
    int nx = 0, ny = 0, steps = 0;
    double dt = 0.0, dx = 0.0, dy = 0.0;
    double vx = 0.0, vy = 0.0, r = 0.0;
    double robin_alpha = 1.0, robin_beta = 1.0;
};

const std::set<std::string>& allowedConfigKeys() {
    static const std::set<std::string> keys = {
        "case", "nx", "ny", "steps", "dt", "dx", "dy",
        "vx", "vy", "r", "robin_alpha", "robin_beta"
    };
    return keys;
}

bool parseConfigFile(const std::string& path, Config& cfg) {
    std::ifstream ifs(path.c_str());
    if (!ifs.is_open()) return false;
    std::ostringstream ss;
    ss << ifs.rdbuf();
    if (!ifs.good() && !ifs.eof()) return false;
    std::map<std::string, JVal> obj;
    if (!parseFlatJsonObj(ss.str(), obj)) return false;

    // Reject any parameter not part of the documented protocol.
    for (const auto& kv : obj) {
        if (allowedConfigKeys().find(kv.first) == allowedConfigKeys().end()) return false;
    }

    auto reqStr = [&](const std::string& k, std::string& dst) -> bool {
        auto it = obj.find(k);
        if (it == obj.end() || it->second.type != JVal::Str) return false;
        dst = it->second.str;
        return true;
    };
    auto reqInt = [&](const std::string& k, int lo, int hi, int& dst) -> bool {
        auto it = obj.find(k);
        if (it == obj.end() || it->second.type != JVal::Num || !it->second.is_int) return false;
        if (it->second.iv < lo || it->second.iv > hi) return false;
        dst = static_cast<int>(it->second.iv);
        return true;
    };
    auto reqNum = [&](const std::string& k, double& dst) -> bool {
        auto it = obj.find(k);
        if (it == obj.end() || it->second.type != JVal::Num) return false;
        dst = it->second.num;
        return std::isfinite(dst);
    };
    auto optNum = [&](const std::string& k, double def, double& dst) -> bool {
        auto it = obj.find(k);
        if (it == obj.end()) { dst = def; return true; }
        if (it->second.type != JVal::Num || !std::isfinite(it->second.num)) return false;
        dst = it->second.num;
        return true;
    };

    if (!reqStr("case", cfg.case_name)) return false;
    if (cfg.case_name == "mms_dirichlet") cfg.kind = CaseKind::MmsDirichlet;
    else if (cfg.case_name == "mms_mixed") cfg.kind = CaseKind::MmsMixed;
    else if (cfg.case_name == "neumann_conserve") cfg.kind = CaseKind::NeumannConserve;
    else if (cfg.case_name == "stiff_aniso") cfg.kind = CaseKind::StiffAniso;
    else return false;  // unknown case / boundary type

    if (!reqInt("nx", 5, 257, cfg.nx) || !reqInt("ny", 5, 257, cfg.ny) ||
        !reqInt("steps", 1, 5000, cfg.steps)) return false;
    if (!reqNum("dt", cfg.dt) || !(cfg.dt > 0.0)) return false;
    if (!reqNum("dx", cfg.dx) || !(cfg.dx > 0.0)) return false;
    if (!reqNum("dy", cfg.dy) || !(cfg.dy > 0.0)) return false;
    if (!optNum("vx", 0.0, cfg.vx) || !optNum("vy", 0.0, cfg.vy) ||
        !optNum("r", 0.0, cfg.r) || !(cfg.r >= 0.0)) return false;
    if (!optNum("robin_alpha", 1.0, cfg.robin_alpha) || !(cfg.robin_alpha >= 0.0)) return false;
    if (!optNum("robin_beta", 1.0, cfg.robin_beta) || !(cfg.robin_beta > 0.0)) return false;

    // The closed-domain conservation case is only defined for pure diffusion.
    if (cfg.kind == CaseKind::NeumannConserve &&
        (cfg.vx != 0.0 || cfg.vy != 0.0 || cfg.r != 0.0)) return false;
    return true;
}

// ---------------------------------------------------------------------------
// Manufactured solutions / source terms / initial data (protocol definitions)
// ---------------------------------------------------------------------------
double exactSolution(const Config& cfg, double x, double y, double t) {
    if (cfg.kind == CaseKind::MmsDirichlet) {
        return std::exp(-t) * std::sin(PI * x) * std::sin(PI * y);
    }
    if (cfg.kind == CaseKind::MmsMixed) {
        return (1.0 + 0.5 * t * t) * std::cos(PI * x) * (1.0 + std::cos(0.5 * PI * y));
    }
    return 0.0;
}

double sourceTerm(const Config& cfg, double x, double y, double t) {
    if (cfg.kind == CaseKind::MmsDirichlet) {
        double e = std::exp(-t);
        double sx = std::sin(PI * x), cx = std::cos(PI * x);
        double sy = std::sin(PI * y), cy = std::cos(PI * y);
        double u = e * sx * sy;
        return -u + cfg.vx * (e * PI * cx * sy) + cfg.vy * (e * PI * sx * cy)
             + (PI * PI * (cfg.dx + cfg.dy) + cfg.r) * u;
    }
    if (cfg.kind == CaseKind::MmsMixed) {
        double phi = 1.0 + 0.5 * t * t;
        double cx = std::cos(PI * x), sx = std::sin(PI * x);
        double cy2 = std::cos(0.5 * PI * y), sy2 = std::sin(0.5 * PI * y);
        double gy = 1.0 + cy2;
        double u = phi * cx * gy;
        double ut = t * cx * gy;
        double ux = -PI * phi * sx * gy;
        double uy = -0.5 * PI * phi * cx * sy2;
        double uxx = -PI * PI * u;
        double uyy = -0.25 * PI * PI * phi * cx * cy2;
        return ut + cfg.vx * ux + cfg.vy * uy - cfg.dx * uxx - cfg.dy * uyy + cfg.r * u;
    }
    if (cfg.kind == CaseKind::StiffAniso) {
        double dx0 = x - 0.4, dy0 = y - 0.5;
        return 2.0 * std::exp(-20.0 * (dx0 * dx0 + dy0 * dy0));
    }
    return 0.0;
}

double initialValue(const Config& cfg, double x, double y) {
    if (cfg.kind == CaseKind::MmsDirichlet || cfg.kind == CaseKind::MmsMixed)
        return exactSolution(cfg, x, y, 0.0);
    if (cfg.kind == CaseKind::NeumannConserve) {
        double dx0 = x - 0.3, dy0 = y - 0.7;
        return 1.0 + std::exp(-25.0 * (dx0 * dx0 + dy0 * dy0));
    }
    return (1.0 - x) + 0.5 * std::sin(PI * x) * std::cos(PI * y);
}

// Prescribed Robin data g(x,t) for the top edge of mms_mixed:
//   alpha*u + beta*du/dn = (alpha - (pi/2)*beta) * phi(t) * cos(pi*x)
double robinBoundaryData(const Config& cfg, double x, double t) {
    double phi = 1.0 + 0.5 * t * t;
    return (cfg.robin_alpha - 0.5 * PI * cfg.robin_beta) * phi * std::cos(PI * x);
}

bool isDirichletNode(const Config& cfg, int i, int j, int nx, int ny) {
    switch (cfg.kind) {
        case CaseKind::MmsDirichlet:
            return i == 0 || i == nx - 1 || j == 0 || j == ny - 1;
        case CaseKind::MmsMixed:
            return j == 0;  // bottom edge only
        case CaseKind::StiffAniso:
            return i == 0 || i == nx - 1;  // left = 1, right = 0
        case CaseKind::NeumannConserve:
            return false;
    }
    return false;
}

double dirichletValue(const Config& cfg, int i, int j, int nx, int ny, double t) {
    double x = static_cast<double>(i) / static_cast<double>(nx - 1);
    double y = static_cast<double>(j) / static_cast<double>(ny - 1);
    if (cfg.kind == CaseKind::StiffAniso) {
        return i == 0 ? 1.0 : 0.0;
    }
    if (cfg.kind == CaseKind::MmsMixed && j == 0) {
        return exactSolution(cfg, x, 0.0, t);
    }
    return exactSolution(cfg, x, y, t);  // mms_dirichlet boundary values
}

// Trapezoidal discrete mass with half weights on every boundary node.
double trapezoidalMass(const Config& cfg, const std::vector<double>& u) {
    const int nx = cfg.nx, ny = cfg.ny;
    const double hx = 1.0 / static_cast<double>(nx - 1);
    const double hy = 1.0 / static_cast<double>(ny - 1);
    double m = 0.0;
    for (int j = 0; j < ny; ++j) {
        double wy = (j == 0 || j == ny - 1) ? 0.5 : 1.0;
        for (int i = 0; i < nx; ++i) {
            double wx = (i == 0 || i == nx - 1) ? 0.5 : 1.0;
            m += wx * wy * u[static_cast<size_t>(j * nx + i)];
        }
    }
    return m * hx * hy;
}

// ---------------------------------------------------------------------------
// Sparse CSR matrix + matrix-vector product
// ---------------------------------------------------------------------------
struct CsrMatrix {
    int n = 0;
    std::vector<int> rowPtr;
    std::vector<int> colIdx;
    std::vector<double> values;

    double infinityNorm() const {
        double m = 0.0;
        for (int i = 0; i < n; ++i) {
            double s = 0.0;
            for (int p = rowPtr[i]; p < rowPtr[i + 1]; ++p) s += std::abs(values[p]);
            if (s > m) m = s;
        }
        return m;
    }
    bool allFinite() const {
        for (double v : values)
            if (!std::isfinite(v)) return false;
        return true;
    }
};

void csrMatVec(const CsrMatrix& A, const std::vector<double>& x, std::vector<double>& y) {
    for (int i = 0; i < A.n; ++i) {
        double s = 0.0;
        for (int p = A.rowPtr[i]; p < A.rowPtr[i + 1]; ++p)
            s += A.values[p] * x[static_cast<size_t>(A.colIdx[p])];
        y[static_cast<size_t>(i)] = s;
    }
}

double relativeResidualInf(const CsrMatrix& A, const std::vector<double>& b,
                          const std::vector<double>& x, double aInf) {
    std::vector<double> ax(static_cast<size_t>(A.n), 0.0);
    csrMatVec(A, x, ax);
    double rn = 0.0, bn = 0.0, xn = 0.0;
    for (int i = 0; i < A.n; ++i) {
        rn = std::max(rn, std::abs(b[static_cast<size_t>(i)] - ax[static_cast<size_t>(i)]));
        bn = std::max(bn, std::abs(b[static_cast<size_t>(i)]));
        xn = std::max(xn, std::abs(x[static_cast<size_t>(i)]));
    }
    double denom = aInf * xn + bn;
    return denom > 0.0 ? rn / denom : rn;
}

// Preconditioner-free BiCGSTAB (the CN matrices are strongly diagonally
// scaled by the implicit step and converge quickly on the protocol cases).
// Returns false on breakdown / non-convergence / non-finite iterates.
bool bicgStabSolve(const CsrMatrix& A, const std::vector<double>& b,
                    std::vector<double>& x, double rtol, int maxit,
                    int& itersUsed) {
    const int n = A.n;
    itersUsed = 0;
    std::vector<double> r(static_cast<size_t>(n)), rHat(static_cast<size_t>(n));
    std::vector<double> p(static_cast<size_t>(n)), v(static_cast<size_t>(n));
    std::vector<double> s(static_cast<size_t>(n)), t(static_cast<size_t>(n));
    std::vector<double> ax(static_cast<size_t>(n));

    csrMatVec(A, x, ax);
    double bNorm2 = 0.0;
    for (int i = 0; i < n; ++i) {
        r[static_cast<size_t>(i)] = b[static_cast<size_t>(i)] - ax[static_cast<size_t>(i)];
        bNorm2 += b[static_cast<size_t>(i)] * b[static_cast<size_t>(i)];
    }
    double bNorm = std::sqrt(bNorm2);
    double rNorm2 = 0.0;
    for (double ri : r) rNorm2 += ri * ri;
    double rNorm = std::sqrt(rNorm2);
    if (!std::isfinite(rNorm)) return false;
    if (rNorm <= rtol * std::max(bNorm, 1.0)) { itersUsed = 0; return true; }

    rHat = r;  // fixed shadow residual
    double rhoPrev = 1.0, alpha = 1.0, omega = 1.0;
    for (int it = 1; it <= maxit; ++it) {
        double rho = 0.0;
        for (int i = 0; i < n; ++i)
            rho += rHat[static_cast<size_t>(i)] * r[static_cast<size_t>(i)];
        if (rho == 0.0 || !std::isfinite(rho)) return false;

        if (it == 1) {
            p = r;
        } else {
            double beta = (rho / rhoPrev) * (alpha / omega);
            for (int i = 0; i < n; ++i) {
                size_t z = static_cast<size_t>(i);
                p[z] = r[z] + beta * (p[z] - omega * v[z]);
            }
        }

        csrMatVec(A, p, v);
        double rHatV = 0.0;
        for (int i = 0; i < n; ++i)
            rHatV += rHat[static_cast<size_t>(i)] * v[static_cast<size_t>(i)];
        if (rHatV == 0.0 || !std::isfinite(rHatV)) return false;
        alpha = rho / rHatV;

        double sNorm2 = 0.0;
        for (int i = 0; i < n; ++i) {
            size_t z = static_cast<size_t>(i);
            s[z] = r[z] - alpha * v[z];
            sNorm2 += s[z] * s[z];
        }
        if (!std::isfinite(std::sqrt(sNorm2))) return false;
        if (std::sqrt(sNorm2) <= rtol * std::max(bNorm, 1.0)) {
            for (int i = 0; i < n; ++i)
                x[static_cast<size_t>(i)] += alpha * p[static_cast<size_t>(i)];
            itersUsed = it;
            return true;
        }

        csrMatVec(A, s, t);
        double tt = 0.0, ts = 0.0;
        for (int i = 0; i < n; ++i) {
            size_t z = static_cast<size_t>(i);
            tt += t[z] * t[z];
            ts += t[z] * s[z];
        }
        if (tt == 0.0 || !std::isfinite(tt)) return false;
        omega = ts / tt;
        if (!std::isfinite(omega)) return false;

        double rNewNorm2 = 0.0;
        for (int i = 0; i < n; ++i) {
            size_t z = static_cast<size_t>(i);
            x[z] += alpha * p[z] + omega * s[z];
            r[z] = s[z] - omega * t[z];
            rNewNorm2 += r[z] * r[z];
        }
        rhoPrev = rho;
        double rNewNorm = std::sqrt(rNewNorm2);
        if (!std::isfinite(rNewNorm)) return false;
        if (rNewNorm <= rtol * std::max(bNorm, 1.0)) {
            itersUsed = it;
            return true;
        }
    }
    itersUsed = maxit;
    return false;  // did not reach the accuracy gate
}

// ---------------------------------------------------------------------------
// Full solve: assemble CN system once (matrix is time-independent for the
// constant-coefficient protocol cases), then advance every step.
// ---------------------------------------------------------------------------
struct SolveResult {
    bool ok = false;
    double l2_error = 0.0, linf_error = 0.0;
    double mass_init = 0.0, mass_final = 0.0, mass_drift = 0.0;
    double u_min = 0.0, u_max = 0.0;
    double max_rel_residual = 0.0;
    int total_linear_iters = 0;
    std::string field_hash;
};

struct RowEntry { int col; double val; };

void addCoefficient(std::vector<RowEntry>& row, int col, double c) {
    for (RowEntry& e : row) {
        if (e.col == col) { e.val += c; return; }
    }
    row.push_back({col, c});
}

void buildForcing(const Config& cfg, double t, std::vector<double>& s) {
    const int nx = cfg.nx, ny = cfg.ny;
    const double hx = 1.0 / static_cast<double>(nx - 1);
    const double hy = 1.0 / static_cast<double>(ny - 1);
    for (int j = 0; j < ny; ++j) {
        for (int i = 0; i < nx; ++i) {
            int k = j * nx + i;
            double x = static_cast<double>(i) * hx;
            double y = static_cast<double>(j) * hy;
            s[static_cast<size_t>(k)] = sourceTerm(cfg, x, y, t);
        }
    }
    // Robin boundary closure forcing on the top edge (mms_mixed, y = 1).
    if (cfg.kind == CaseKind::MmsMixed) {
        for (int i = 0; i < nx; ++i) {
            int k = (ny - 1) * nx + i;
            double x = static_cast<double>(i) * hx;
            double g = robinBoundaryData(cfg, x, t);
            double diffusionForcing = 2.0 * cfg.dy * g / (cfg.robin_beta * hy);
            double convectionForcing = -cfg.vy * g / cfg.robin_beta;
            s[static_cast<size_t>(k)] += diffusionForcing + convectionForcing;
        }
    }
}

SolveResult runSolve(const Config& cfg) {
    SolveResult res;
    const int nx = cfg.nx, ny = cfg.ny;
    const int N = nx * ny;
    const double hx = 1.0 / static_cast<double>(nx - 1);
    const double hy = 1.0 / static_cast<double>(ny - 1);

    std::vector<double> u(static_cast<size_t>(N), 0.0);
    for (int j = 0; j < ny; ++j)
        for (int i = 0; i < nx; ++i)
            u[static_cast<size_t>(j * nx + i)] =
                initialValue(cfg, static_cast<double>(i) * hx, static_cast<double>(j) * hy);
    res.mass_init = trapezoidalMass(cfg, u);

    // ---- Assemble the spatial operator A (du/dt = A u + s(t)) -----------
    std::vector<std::vector<RowEntry>> aRows(static_cast<size_t>(N));
    std::vector<unsigned char> dirMask(static_cast<size_t>(N), 0);

    for (int j = 0; j < ny; ++j) {
        for (int i = 0; i < nx; ++i) {
            const int k = j * nx + i;
            if (isDirichletNode(cfg, i, j, nx, ny)) {
                dirMask[static_cast<size_t>(k)] = 1;
                continue;
            }
            std::vector<RowEntry>& row = aRows[static_cast<size_t>(k)];

            // ---- x direction -------------------------------------------------
            if (i == 0 || i == nx - 1) {
                // Evolving vertical edge is a homogeneous Neumann edge for all
                // non-Dirichlet protocol cases (mirror ghost node). The
                // second-order central Neumann closure yields the
                // factor-two boundary diffusion stencil that is exactly
                // conservative under the trapezoidal boundary weights.
                int inward = (i == 0) ? k + 1 : k - 1;
                addCoefficient(row, inward, 2.0 * cfg.dx / (hx * hx));
                addCoefficient(row, k, -2.0 * cfg.dx / (hx * hx));
                // Central convection with the mirrored ghost gives u_x = 0.
            } else {
                addCoefficient(row, k - 1, cfg.dx / (hx * hx) + cfg.vx / (2.0 * hx));
                addCoefficient(row, k, -2.0 * cfg.dx / (hx * hx));
                addCoefficient(row, k + 1, cfg.dx / (hx * hx) - cfg.vx / (2.0 * hx));
            }

            // ---- y direction --------------------------------------------------
            if (j == 0) {
                // Bottom evolving edge: homogeneous Neumann mirror closure.
                addCoefficient(row, k + nx, 2.0 * cfg.dy / (hy * hy));
                addCoefficient(row, k, -2.0 * cfg.dy / (hy * hy));
            } else if (j == ny - 1 && cfg.kind == CaseKind::MmsMixed) {
                // Top Robin edge: alpha*u + beta*u_n = g.
                // Ghost elimination:
                //   u_yy = 2(u_{j-1}-u_j)/hy^2 + 2(g-alpha u_j)/(beta hy)
                //   u_y  = (g-alpha u_j)/beta  (used by the convection term)
                double invBetaHy = 1.0 / (cfg.robin_beta * hy);
                addCoefficient(row, k - nx, 2.0 * cfg.dy / (hy * hy));
                addCoefficient(row, k, -2.0 * cfg.dy / (hy * hy)
                                            - 2.0 * cfg.dy * cfg.robin_alpha * invBetaHy
                                            + cfg.vy * cfg.robin_alpha / cfg.robin_beta);
            } else if (j == ny - 1) {
                // Top evolving edge: homogeneous Neumann mirror closure.
                addCoefficient(row, k - nx, 2.0 * cfg.dy / (hy * hy));
                addCoefficient(row, k, -2.0 * cfg.dy / (hy * hy));
            } else {
                addCoefficient(row, k - nx, cfg.dy / (hy * hy) + cfg.vy / (2.0 * hy));
                addCoefficient(row, k, -2.0 * cfg.dy / (hy * hy));
                addCoefficient(row, k + nx, cfg.dy / (hy * hy) - cfg.vy / (2.0 * hy));
            }

            // Linear reaction decay -r u.
            if (cfg.r != 0.0) addCoefficient(row, k, -cfg.r);
        }
    }

    // ---- Build CSR A and the constant Crank-Nicolson matrix B ------------
    CsrMatrix A, B;
    A.n = B.n = N;
    A.rowPtr.assign(static_cast<size_t>(N + 1), 0);
    B.rowPtr.assign(static_cast<size_t>(N + 1), 0);
    for (int k = 0; k < N; ++k) {
        A.rowPtr[static_cast<size_t>(k)] = static_cast<int>(A.colIdx.size());
        B.rowPtr[static_cast<size_t>(k)] = static_cast<int>(B.colIdx.size());
        if (dirMask[static_cast<size_t>(k)]) {
            B.colIdx.push_back(k);
            B.values.push_back(1.0);
        } else {
            for (const RowEntry& e : aRows[static_cast<size_t>(k)]) {
                A.colIdx.push_back(e.col);
                A.values.push_back(e.val);
                double bv = (e.col == k) ? (1.0 - 0.5 * cfg.dt * e.val)
                                        : (-0.5 * cfg.dt * e.val);
                B.colIdx.push_back(e.col);
                B.values.push_back(bv);
            }
        }
    }
    A.rowPtr[static_cast<size_t>(N)] = static_cast<int>(A.colIdx.size());
    B.rowPtr[static_cast<size_t>(N)] = static_cast<int>(B.colIdx.size());
    if (!A.allFinite() || !B.allFinite() || !std::isfinite(cfg.dt)) { res.ok = false; return res; }
    const double bInf = B.infinityNorm();

    // ---- Time integration --------------------------------------------------
    std::vector<double> sN(static_cast<size_t>(N), 0.0);
    std::vector<double> sP(static_cast<size_t>(N), 0.0);
    std::vector<double> au(static_cast<size_t>(N), 0.0);
    std::vector<double> rhs(static_cast<size_t>(N), 0.0);
    std::vector<double> x(static_cast<size_t>(N), 0.0);

    double maxRelRes = 0.0;
    int totalIters = 0;

    for (int step = 0; step < cfg.steps; ++step) {
        double tN = static_cast<double>(step) * cfg.dt;
        double tP = static_cast<double>(step + 1) * cfg.dt;
        buildForcing(cfg, tN, sN);
        buildForcing(cfg, tP, sP);
        if (!std::isfinite(tP) || !std::isfinite(sN[0]) || !std::isfinite(sP[0])) {
            res.ok = false; return res;
        }

        csrMatVec(A, u, au);
        for (int k = 0; k < N; ++k) {
            size_t z = static_cast<size_t>(k);
            rhs[z] = u[z] + 0.5 * cfg.dt * (au[z] + sN[z] + sP[z]);
        }
        for (int k = 0; k < N; ++k) {
            if (dirMask[static_cast<size_t>(k)]) {
                int i = k % nx, j = k / nx;
                rhs[static_cast<size_t>(k)] =
                    dirichletValue(cfg, i, j, nx, ny, tP);
            }
        }
        for (double v : rhs)
            if (!std::isfinite(v)) { res.ok = false; return res; }

        x = u;  // warm start from the previous time level
        int iters = 0;
        if (!bicgStabSolve(B, rhs, x, SOLVER_RTOL, SOLVER_MAXIT, iters)) {
            res.ok = false; return res;  // linear solve failed accuracy gate
        }
        totalIters += iters;

        double rel = relativeResidualInf(B, rhs, x, bInf);
        if (!std::isfinite(rel)) { res.ok = false; return res; }
        if (rel > maxRelRes) maxRelRes = rel;

        // Exact Dirichlet clamping removes iterative-solve drift on the
        // constrained boundary nodes before the next operator evaluation.
        for (int k = 0; k < N; ++k) {
            if (dirMask[static_cast<size_t>(k)]) {
                int i = k % nx, j = k / nx;
                x[static_cast<size_t>(k)] =
                    dirichletValue(cfg, i, j, nx, ny, tP);
            }
        }
        for (double v : x)
            if (!std::isfinite(v)) { res.ok = false; return res; }

        u.swap(x);
    }

    const double tEnd = static_cast<double>(cfg.steps) * cfg.dt;
    if (!std::isfinite(tEnd)) { res.ok = false; return res; }

    // ---- Diagnostics, errors and canonical field hash ---------------------
    double l2Sq = 0.0, linf = 0.0;
    double umin = std::numeric_limits<double>::infinity();
    double umax = -std::numeric_limits<double>::infinity();
    std::string hbuf;
    hbuf.reserve(static_cast<size_t>(N) * 16);
    char nbuf[32];
    for (int j = 0; j < ny; ++j) {
        for (int i = 0; i < nx; ++i) {
            int k = j * nx + i;
            double val = u[static_cast<size_t>(k)];
            if (val < umin) umin = val;
            if (val > umax) umax = val;
            if (cfg.kind == CaseKind::MmsDirichlet || cfg.kind == CaseKind::MmsMixed) {
                double ref = exactSolution(cfg, static_cast<double>(i) * hx,
                                           static_cast<double>(j) * hy, tEnd);
                double diff = std::abs(val - ref);
                l2Sq += diff * diff;
                if (diff > linf) linf = diff;
            }
            double quantized = std::abs(val) < 1.0e-12 ? 0.0 : val;
            std::snprintf(nbuf, sizeof(nbuf), "%.6f\n", quantized);
            hbuf += nbuf;
        }
    }

    res.ok = true;
    res.l2_error = (cfg.kind == CaseKind::MmsDirichlet || cfg.kind == CaseKind::MmsMixed)
                       ? std::sqrt(l2Sq * hx * hy) : 0.0;
    res.linf_error = linf;
    res.mass_final = trapezoidalMass(cfg, u);
    res.mass_drift = std::abs(res.mass_init) > 1.0e-30
                         ? std::abs(res.mass_final - res.mass_init) / std::abs(res.mass_init)
                         : 0.0;
    res.u_min = umin;
    res.u_max = umax;
    res.max_rel_residual = maxRelRes;
    res.total_linear_iters = totalIters;
    res.field_hash = hex64(fnv1a64(hbuf));
    return res;
}

// ---------------------------------------------------------------------------
// Built-in four-in-one performance / accuracy benchmark (parameters fixed by
// the project protocol, see README.md)
// ---------------------------------------------------------------------------
Config makeBenchConfig(CaseKind kind, const std::string& name, int nx, int ny,
                       int steps, double dt, double dx, double dy,
                       double vx, double vy, double r,
                       double ra = 1.0, double rb = 1.0) {
    Config c;
    c.kind = kind;
    c.case_name = name;
    c.nx = nx; c.ny = ny; c.steps = steps;
    c.dt = dt; c.dx = dx; c.dy = dy;
    c.vx = vx; c.vy = vy; c.r = r;
    c.robin_alpha = ra; c.robin_beta = rb;
    return c;
}

double refinementOrder(double coarseError, double fineError) {
    if (!(coarseError > 0.0) || !(fineError > 0.0) || coarseError <= fineError)
        return 0.0;
    return std::log(coarseError / fineError) / std::log(2.0);
}

int runBench() {
    auto t0 = std::chrono::steady_clock::now();

    // 1) mms_dirichlet two-level second-order convergence check.
    Config dCoarse = makeBenchConfig(CaseKind::MmsDirichlet, "mms_dirichlet",
                                     17, 17, 16, 0.02, 0.2, 0.15, 0.5, -0.4, 0.3);
    Config dFine = makeBenchConfig(CaseKind::MmsDirichlet, "mms_dirichlet",
                                   33, 33, 32, 0.01, 0.2, 0.15, 0.5, -0.4, 0.3);
    SolveResult rdC = runSolve(dCoarse);
    SolveResult rdF = runSolve(dFine);
    if (!rdC.ok || !rdF.ok) { printInvalid(); return 1; }
    double dirOrder = refinementOrder(rdC.l2_error, rdF.l2_error);

    // 2) mms_mixed two-level second-order convergence check (mixed BCs).
    Config mCoarse = makeBenchConfig(CaseKind::MmsMixed, "mms_mixed",
                                    17, 17, 16, 0.02, 0.25, 0.10, 0.4, -0.3, 0.5,
                                    1.5, 0.8);
    Config mFine = makeBenchConfig(CaseKind::MmsMixed, "mms_mixed",
                                   33, 33, 32, 0.01, 0.25, 0.10, 0.4, -0.3, 0.5,
                                   1.5, 0.8);
    SolveResult rmC = runSolve(mCoarse);
    SolveResult rmF = runSolve(mFine);
    if (!rmC.ok || !rmF.ok) { printInvalid(); return 1; }
    double mixOrder = refinementOrder(rmC.l2_error, rmF.l2_error);

    // 3) Pure adiabatic closed-domain mass conservation.
    Config nc = makeBenchConfig(CaseKind::NeumannConserve, "neumann_conserve",
                                33, 33, 60, 0.01, 0.4, 0.15, 0.0, 0.0, 0.0);
    SolveResult rn = runSolve(nc);
    if (!rn.ok) { printInvalid(); return 1; }

    // 4) 65x65 strongly anisotropic rigid long-step solve.
    Config sa = makeBenchConfig(CaseKind::StiffAniso, "stiff_aniso",
                                65, 65, 40, 0.02, 1.0, 0.05, 0.8, -0.3, 0.1);
    SolveResult rs = runSolve(sa);
    if (!rs.ok) { printInvalid(); return 1; }

    double maxRes = std::max({rdC.max_rel_residual, rdF.max_rel_residual,
                              rmC.max_rel_residual, rmF.max_rel_residual,
                              rn.max_rel_residual, rs.max_rel_residual});

    // Deterministic checksum over the four final fields' canonical digests.
    std::string csInput;
    csInput += rdC.field_hash; csInput.push_back('|');
    csInput += rdF.field_hash; csInput.push_back('|');
    csInput += rmC.field_hash; csInput.push_back('|');
    csInput += rmF.field_hash; csInput.push_back('|');
    csInput += rn.field_hash; csInput.push_back('|');
    csInput += rs.field_hash;
    std::string checksum = hex64(fnv1a64(csInput));

    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    size_t rss = getPeakRssBytes();

    std::cout << std::setprecision(15)
              << "{\"ok\":true"
              << ",\"dirichlet_order\":" << dirOrder
              << ",\"mixed_order\":" << mixOrder
              << ",\"mass_drift\":" << rn.mass_drift
              << ",\"stiff_iters\":" << rs.total_linear_iters
              << ",\"max_rel_residual\":" << maxRes
              << ",\"checksum\":\"" << checksum << "\""
              << ",\"seconds\":" << seconds
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) {
        return pdesolver::runBench();
    }
    if (argc == 3 && std::strcmp(argv[1], "solve") == 0) {
        pdesolver::Config cfg;
        if (!pdesolver::parseConfigFile(argv[2], cfg)) {
            pdesolver::printInvalid();
            return 1;
        }
        pdesolver::SolveResult r = pdesolver::runSolve(cfg);
        if (!r.ok) {
            pdesolver::printInvalid();
            return 1;
        }
        std::cout << std::setprecision(15)
                  << "{\"op\":\"solve\",\"ok\":true,\"case\":\"" << cfg.case_name << "\""
                  << ",\"nx\":" << cfg.nx << ",\"ny\":" << cfg.ny << ",\"steps\":" << cfg.steps
                  << ",\"l2_error\":" << r.l2_error << ",\"linf_error\":" << r.linf_error
                  << ",\"mass_init\":" << r.mass_init << ",\"mass_final\":" << r.mass_final
                  << ",\"mass_drift\":" << r.mass_drift << ",\"u_min\":" << r.u_min
                  << ",\"u_max\":" << r.u_max
                  << ",\"total_linear_iters\":" << r.total_linear_iters
                  << ",\"max_rel_residual\":" << r.max_rel_residual
                  << ",\"field_hash\":\"" << r.field_hash << "\"}\n";
        return 0;
    }
    pdesolver::printInvalid();
    return 1;
}

