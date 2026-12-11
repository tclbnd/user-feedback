#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <vector>

namespace {

constexpr double PI = 3.14159265358979323846;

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
    return static_cast<size_t>(ru.ru_maxrss);
#else
    return static_cast<size_t>(ru.ru_maxrss) * 1024ULL;
#endif
}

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
            if (!flt) { v.is_int = true; v.iv = std::strtoll(tok.c_str(), nullptr, 10); }
        } else {
            return false;
        }
        if (out.count(key)) return false;
        out[key] = std::move(v);
        skipWs();
        if (pos >= s.size()) return false;
        if (s[pos] == '}') { ++pos; skipWs(); return pos == s.size(); }
        if (s[pos] != ',') return false;
        ++pos;
    }
    return false;
}

enum class CaseKind { MmsDirichlet, MmsMixed, NeumannConserve, StiffAniso };

struct Config {
    CaseKind kind = CaseKind::MmsDirichlet;
    std::string case_name;
    int nx = 0, ny = 0, steps = 0;
    double dt = 0.0, dx = 0.0, dy = 0.0, vx = 0.0, vy = 0.0, r = 0.0;
    double robin_alpha = 1.0, robin_beta = 1.0;
};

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
        return -u + cfg.vx * (e * PI * cx * sy) + cfg.vy * (e * PI * sx * cy) + (PI * PI * (cfg.dx + cfg.dy) + cfg.r) * u;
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
    if (cfg.kind == CaseKind::MmsDirichlet || cfg.kind == CaseKind::MmsMixed) return exactSolution(cfg, x, y, 0.0);
    if (cfg.kind == CaseKind::NeumannConserve) {
        double dx0 = x - 0.3, dy0 = y - 0.7;
        return 1.0 + std::exp(-25.0 * (dx0 * dx0 + dy0 * dy0));
    }
    return (1.0 - x) + 0.5 * std::sin(PI * x) * std::cos(PI * y);
}

double trapezoidalMass(const Config& cfg, const std::vector<double>& u) {
    const double hx = 1.0 / static_cast<double>(cfg.nx - 1);
    const double hy = 1.0 / static_cast<double>(cfg.ny - 1);
    double m = 0.0;
    for (int j = 0; j < cfg.ny; ++j) {
        double wy = (j == 0 || j == cfg.ny - 1) ? 0.5 : 1.0;
        for (int i = 0; i < cfg.nx; ++i) {
            double wx = (i == 0 || i == cfg.nx - 1) ? 0.5 : 1.0;
            m += wx * wy * u[static_cast<size_t>(j * cfg.nx + i)];
        }
    }
    return m * hx * hy;
}

struct SolveResult {
    bool ok = false;
    double l2_error = 0.0, linf_error = 0.0, mass_init = 0.0, mass_final = 0.0, mass_drift = 0.0;
    double u_min = 0.0, u_max = 0.0, max_rel_residual = 0.0;
    int total_linear_iters = 0;
    std::string field_hash;
};

// Lightweight explicit forward Euler baseline with first-order boundary updates
SolveResult solveExplicitBaseline(const Config& cfg) {
    SolveResult res;
    const int nx = cfg.nx, ny = cfg.ny, N = nx * ny;
    const double hx = 1.0 / static_cast<double>(nx - 1);
    const double hy = 1.0 / static_cast<double>(ny - 1);

    std::vector<double> u(N, 0.0), un(N, 0.0);
    for (int j = 0; j < ny; ++j) {
        for (int i = 0; i < nx; ++i) {
            u[static_cast<size_t>(j * nx + i)] = initialValue(cfg, i * hx, j * hy);
        }
    }
    res.mass_init = trapezoidalMass(cfg, u);

    for (int step = 0; step < cfg.steps; ++step) {
        double t0 = step * cfg.dt;
        double t1 = (step + 1) * cfg.dt;
        un = u;
        for (int j = 1; j < ny - 1; ++j) {
            for (int i = 1; i < nx - 1; ++i) {
                int k = j * nx + i;
                double uxx = (u[k - 1] - 2.0 * u[k] + u[k + 1]) / (hx * hx);
                double uyy = (u[k - nx] - 2.0 * u[k] + u[k + nx]) / (hy * hy);
                double ux = (u[k + 1] - u[k - 1]) / (2.0 * hx);
                double uy = (u[k + nx] - u[k - nx]) / (2.0 * hy);
                double f = sourceTerm(cfg, i * hx, j * hy, t0);
                un[k] = u[k] + cfg.dt * (cfg.dx * uxx + cfg.dy * uyy - cfg.vx * ux - cfg.vy * uy - cfg.r * u[k] + f);
            }
        }
        // First-order boundary copy / Dirichlet clamping
        for (int i = 0; i < nx; ++i) {
            if (cfg.kind == CaseKind::MmsDirichlet) {
                un[i] = 0.0;
                un[(ny - 1) * nx + i] = 0.0;
            } else if (cfg.kind == CaseKind::MmsMixed) {
                un[i] = exactSolution(cfg, i * hx, 0.0, t1);
                un[(ny - 1) * nx + i] = un[(ny - 2) * nx + i];
            } else {
                un[i] = un[nx + i];
                un[(ny - 1) * nx + i] = un[(ny - 2) * nx + i];
            }
        }
        for (int j = 0; j < ny; ++j) {
            if (cfg.kind == CaseKind::MmsDirichlet) {
                un[j * nx] = 0.0;
                un[j * nx + nx - 1] = 0.0;
            } else if (cfg.kind == CaseKind::StiffAniso) {
                un[j * nx] = 1.0;
                un[j * nx + nx - 1] = 0.0;
            } else {
                un[j * nx] = un[j * nx + 1];
                un[j * nx + nx - 1] = un[j * nx + nx - 2];
            }
        }
        u.swap(un);
        for (double val : u) {
            if (!std::isfinite(val) || std::abs(val) > 1e12) {
                res.ok = false;
                return res;
            }
        }
    }

    double t_end = cfg.steps * cfg.dt;
    double l2_sq = 0.0, linf = 0.0;
    double umin = std::numeric_limits<double>::infinity(), umax = -std::numeric_limits<double>::infinity();
    std::string hbuf;
    char nbuf[32];
    for (int j = 0; j < ny; ++j) {
        for (int i = 0; i < nx; ++i) {
            double val = u[static_cast<size_t>(j * nx + i)];
            if (val < umin) umin = val;
            if (val > umax) umax = val;
            if (cfg.kind == CaseKind::MmsDirichlet || cfg.kind == CaseKind::MmsMixed) {
                double diff = std::abs(val - exactSolution(cfg, i * hx, j * hy, t_end));
                l2_sq += diff * diff;
                if (diff > linf) linf = diff;
            }
            std::snprintf(nbuf, sizeof(nbuf), "%.6f\n", std::abs(val) < 1e-12 ? 0.0 : val);
            hbuf += nbuf;
        }
    }
    res.ok = true;
    res.l2_error = (cfg.kind == CaseKind::MmsDirichlet || cfg.kind == CaseKind::MmsMixed) ? std::sqrt(l2_sq * hx * hy) : 0.0;
    res.linf_error = linf;
    res.mass_final = trapezoidalMass(cfg, u);
    res.mass_drift = std::abs(res.mass_init) > 1e-30 ? std::abs(res.mass_final - res.mass_init) / std::abs(res.mass_init) : 0.0;
    res.u_min = umin;
    res.u_max = umax;
    res.field_hash = hex64(fnv1a64(hbuf));
    return res;
}

void printInvalid() { std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n"; }

bool parseConfig(const std::string& path, Config& cfg) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) return false;
    std::ostringstream ss;
    ss << ifs.rdbuf();
    std::map<std::string, JVal> obj;
    if (!parseFlatJsonObj(ss.str(), obj)) return false;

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
    else return false;

    if (!reqInt("nx", 5, 257, cfg.nx) || !reqInt("ny", 5, 257, cfg.ny) || !reqInt("steps", 1, 5000, cfg.steps)) return false;
    if (!reqNum("dt", cfg.dt) || cfg.dt <= 0.0 || !reqNum("dx", cfg.dx) || cfg.dx <= 0.0 || !reqNum("dy", cfg.dy) || cfg.dy <= 0.0) return false;
    if (!optNum("vx", 0.0, cfg.vx) || !optNum("vy", 0.0, cfg.vy) || !optNum("r", 0.0, cfg.r) || cfg.r < 0.0) return false;
    if (!optNum("robin_alpha", 1.0, cfg.robin_alpha) || cfg.robin_alpha < 0.0) return false;
    if (!optNum("robin_beta", 1.0, cfg.robin_beta) || cfg.robin_beta <= 0.0) return false;
    if (cfg.kind == CaseKind::NeumannConserve && (std::abs(cfg.vx) > 0.0 || std::abs(cfg.vy) > 0.0 || cfg.r > 0.0)) return false;
    return true;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) {
        auto t0 = std::chrono::steady_clock::now();
        Config st{CaseKind::StiffAniso, "stiff_aniso", 65, 65, 40, 0.02, 1.0, 0.05, 0.8, -0.3, 0.1, 1.0, 1.0};
        SolveResult rst = solveExplicitBaseline(st);
        double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        std::cout << "{\"ok\":" << (rst.ok ? "true" : "false")
                  << ",\"dirichlet_order\":0.0,\"mixed_order\":0.0,\"mass_drift\":1.0,\"stiff_iters\":0,\"max_rel_residual\":1.0,\"checksum\":\"0000000000000000\",\"seconds\":"
                  << sec << ",\"peak_rss_bytes\":" << getPeakRssBytes() << "}\n";
        return 1;
    }
    if (argc == 3 && std::strcmp(argv[1], "solve") == 0) {
        Config cfg;
        if (!parseConfig(argv[2], cfg)) { printInvalid(); return 1; }
        SolveResult r = solveExplicitBaseline(cfg);
        if (!r.ok) { printInvalid(); return 1; }
        std::cout << std::setprecision(15)
                  << "{\"op\":\"solve\",\"ok\":true,\"case\":\"" << cfg.case_name << "\""
                  << ",\"nx\":" << cfg.nx << ",\"ny\":" << cfg.ny << ",\"steps\":" << cfg.steps
                  << ",\"l2_error\":" << r.l2_error << ",\"linf_error\":" << r.linf_error
                  << ",\"mass_init\":" << r.mass_init << ",\"mass_final\":" << r.mass_final
                  << ",\"mass_drift\":" << r.mass_drift << ",\"u_min\":" << r.u_min << ",\"u_max\":" << r.u_max
                  << ",\"total_linear_iters\":0,\"max_rel_residual\":0.0,\"field_hash\":\"" << r.field_hash << "\"}\n";
        return 0;
    }
    printInvalid();
    return 1;
}
