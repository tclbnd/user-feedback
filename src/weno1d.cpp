#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

namespace {

enum class BC { Outflow, Reflective, Periodic };

struct Segment { double x0, x1, rho, u, p; };
struct SinRho { double x0, x1, amp, freq, phase; };

struct CaseConfig {
    std::string preset = "sod";
    int nx = 400;
    double xmin = 0.0, xmax = 1.0, t_end = 0.2, gamma = 1.4, cfl = 0.45;
    BC bc_left = BC::Outflow, bc_right = BC::Outflow;
    int max_steps = 200000;
    std::vector<Segment> segments;
    std::vector<SinRho> sins;
};

BC parse_bc(const std::string& s) {
    if (s == "REFLECTIVE") return BC::Reflective;
    if (s == "PERIODIC") return BC::Periodic;
    return BC::Outflow;
}

void apply_preset_defaults(CaseConfig& cfg) {
    if (cfg.preset == "sod") {
        cfg.nx = 400; cfg.xmin = 0.0; cfg.xmax = 1.0; cfg.t_end = 0.2; cfg.gamma = 1.4; cfg.cfl = 0.45;
        cfg.bc_left = BC::Outflow; cfg.bc_right = BC::Outflow;
    } else if (cfg.preset == "shu_osher") {
        cfg.nx = 400; cfg.xmin = -5.0; cfg.xmax = 5.0; cfg.t_end = 1.8; cfg.gamma = 1.4; cfg.cfl = 0.45;
        cfg.bc_left = BC::Outflow; cfg.bc_right = BC::Outflow;
    } else if (cfg.preset == "double_rarefaction") {
        cfg.nx = 400; cfg.xmin = 0.0; cfg.xmax = 1.0; cfg.t_end = 0.15; cfg.gamma = 1.4; cfg.cfl = 0.4;
        cfg.bc_left = BC::Outflow; cfg.bc_right = BC::Outflow;
    } else if (cfg.preset == "blast_sym") {
        cfg.nx = 400; cfg.xmin = 0.0; cfg.xmax = 1.0; cfg.t_end = 0.35; cfg.gamma = 1.4; cfg.cfl = 0.4;
        cfg.bc_left = BC::Reflective; cfg.bc_right = BC::Reflective;
    } else if (cfg.preset == "uniform") {
        cfg.nx = 128; cfg.xmin = 0.0; cfg.xmax = 1.0; cfg.t_end = 0.2; cfg.gamma = 1.4; cfg.cfl = 0.45;
        cfg.bc_left = BC::Periodic; cfg.bc_right = BC::Periodic;
    }
}

bool load_case(const std::string& path, CaseConfig& cfg) {
    std::ifstream in(path);
    if (!in) return false;
    std::vector<std::string> lines;
    std::string line;
    while (std::getline(in, line)) {
        auto hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        std::istringstream iss(line);
        std::string key;
        if (!(iss >> key)) continue;
        if (key == "preset") { iss >> cfg.preset; apply_preset_defaults(cfg); }
        lines.push_back(line);
    }
    for (const auto& l : lines) {
        std::istringstream iss(l);
        std::string key;
        iss >> key;
        if (key == "preset") continue;
        else if (key == "nx") iss >> cfg.nx;
        else if (key == "xmin") iss >> cfg.xmin;
        else if (key == "xmax") iss >> cfg.xmax;
        else if (key == "t_end") iss >> cfg.t_end;
        else if (key == "gamma") iss >> cfg.gamma;
        else if (key == "cfl") iss >> cfg.cfl;
        else if (key == "bc_left") { std::string v; iss >> v; cfg.bc_left = parse_bc(v); }
        else if (key == "bc_right") { std::string v; iss >> v; cfg.bc_right = parse_bc(v); }
        else if (key == "max_steps") iss >> cfg.max_steps;
        else if (key == "segment") {
            Segment seg{}; iss >> seg.x0 >> seg.x1 >> seg.rho >> seg.u >> seg.p;
            cfg.segments.push_back(seg);
        } else if (key == "sin_rho") {
            SinRho sr{}; iss >> sr.x0 >> sr.x1 >> sr.amp >> sr.freq >> sr.phase;
            cfg.sins.push_back(sr);
        }
    }
    return cfg.nx >= 8 && cfg.xmax > cfg.xmin && cfg.gamma > 1.0 && cfg.t_end >= 0.0;
}

using Vec3 = std::array<double, 3>;

inline double pressure_of(const Vec3& U, double gm1) {
    return gm1 * (U[2] - 0.5 * U[1] * U[1] / U[0]);
}

inline Vec3 flux_of(const Vec3& U, double gm1) {
    double rho = U[0];
    double u = U[1] / rho;
    double p = gm1 * (U[2] - 0.5 * U[1] * u);
    return {U[1], U[1] * u + p, (U[2] + p) * u};
}

void exact_sod_sample(double x, double t, double gamma, double& rho, double& u, double& p) {
    constexpr double rhoL = 1.0, uL = 0.0, pL = 1.0;
    constexpr double rhoR = 0.125, uR = 0.0, pR = 0.1;
    if (t <= 0.0) {
        if (x < 0.5) { rho = rhoL; u = uL; p = pL; } else { rho = rhoR; u = uR; p = pR; }
        return;
    }
    double gm1 = gamma - 1.0, gp1 = gamma + 1.0;
    double cL = std::sqrt(gamma * pL / rhoL), cR = std::sqrt(gamma * pR / rhoR);
    double pstar = 0.30313;
    for (int it = 0; it < 20; ++it) {
        double pr = pstar / pL;
        double fL = (2.0 * cL / gm1) * (std::pow(pr, gm1 / (2.0 * gamma)) - 1.0);
        double dfL = (1.0 / (rhoL * cL)) * std::pow(pr, -gp1 / (2.0 * gamma));
        double AR = 2.0 / (gp1 * rhoR), BR = gm1 / gp1 * pR;
        double sq = std::sqrt(AR / (pstar + BR));
        double fR = (pstar - pR) * sq;
        double dfR = sq * (1.0 - 0.5 * (pstar - pR) / (pstar + BR));
        pstar -= (fL + fR) / (dfL + dfR);
    }
    double prL = pstar / pL;
    double fL = (2.0 * cL / gm1) * (std::pow(prL, gm1 / (2.0 * gamma)) - 1.0);
    double AR = 2.0 / (gp1 * rhoR), BR = gm1 / gp1 * pR;
    double fR = (pstar - pR) * std::sqrt(AR / (pstar + BR));
    double ustar = 0.5 * (fR - fL);
    double s = (x - 0.5) / t;
    if (s <= ustar) {
        double shL = uL - cL;
        double stL = ustar - cL * std::pow(pstar / pL, gm1 / (2.0 * gamma));
        if (s <= shL) { rho = rhoL; u = uL; p = pL; }
        else if (s >= stL) { rho = rhoL * std::pow(pstar / pL, 1.0 / gamma); u = ustar; p = pstar; }
        else {
            u = (2.0 / gp1) * (cL + s);
            double c = (2.0 / gp1) * (cL - 0.5 * gm1 * s);
            rho = rhoL * std::pow(c / cL, 2.0 / gm1);
            p = pL * std::pow(c / cL, 2.0 * gamma / gm1);
        }
    } else {
        double pr = pstar / pR;
        double sR = cR * std::sqrt((gp1 / (2.0 * gamma)) * pr + gm1 / (2.0 * gamma));
        if (s >= sR) { rho = rhoR; u = uR; p = pR; }
        else { rho = rhoR * ((pr + gm1 / gp1) / ((gm1 / gp1) * pr + 1.0)); u = ustar; p = pstar; }
    }
}

struct RunResult {
    bool ok = true;
    std::string preset;
    int steps = 0;
    double t = 0.0;
    int nx = 0;
    double min_rho = 0, min_p = 0, max_rho = 0;
    double mass_init = 0, mass_final = 0, mass_rel_err = 0;
    double energy_init = 0, energy_final = 0, energy_rel_err = 0;
    double mom_init = 0, mom_final = 0, mom_abs_err = 0;
    double sym_err = 0, highfreq_span = 0, l1_rho_sod = 0, l1_p_sod = 0;
    std::string digest;
};

uint64_t fnv1a_double(uint64_t h, double v) {
    int64_t q = std::isfinite(v) ? std::llround(v * 1e6) : 0;
    uint64_t x = static_cast<uint64_t>(q);
    for (int b = 0; b < 8; ++b) { h ^= (x & 0xFFu); h *= 1099511628211ULL; x >>= 8; }
    return h;
}

RunResult solve_case(const CaseConfig& cfg, const std::string& dump_path) {
    int nx = cfg.nx;
    double dx = (cfg.xmax - cfg.xmin) / nx;
    double gamma = cfg.gamma, gm1 = gamma - 1.0;
    std::vector<Vec3> U(nx + 2), Un(nx + 2);
    for (int i = 0; i < nx; ++i) {
        double x = cfg.xmin + (i + 0.5) * dx;
        double rho = 1.0, u = 0.0, p = 1.0;
        if (cfg.preset == "sod") {
            if (x < 0.5) { rho = 1.0; u = 0.0; p = 1.0; } else { rho = 0.125; u = 0.0; p = 0.1; }
        } else if (cfg.preset == "shu_osher") {
            if (x < -4.0) { rho = 3.857143; u = 2.629369; p = 10.33333; }
            else { rho = 1.0 + 0.2 * std::sin(5.0 * x); u = 0.0; p = 1.0; }
        } else if (cfg.preset == "double_rarefaction") {
            if (x < 0.5) { rho = 1.0; u = -2.0; p = 0.4; } else { rho = 1.0; u = 2.0; p = 0.4; }
        } else if (cfg.preset == "blast_sym") {
            if (x < 0.25) { rho = 1.0; u = 1.5; p = 5.0; }
            else if (x <= 0.75) { rho = 1.0; u = 0.0; p = 0.1; }
            else { rho = 1.0; u = -1.5; p = 5.0; }
        } else if (cfg.preset == "uniform") {
            rho = 1.2; u = 0.0; p = 1.5;
        } else {
            for (const auto& seg : cfg.segments) if (x >= seg.x0 && x <= seg.x1) { rho = seg.rho; u = seg.u; p = seg.p; }
            for (const auto& sr : cfg.sins) if (x >= sr.x0 && x <= sr.x1) rho += sr.amp * std::sin(sr.freq * x + sr.phase);
        }
        U[i + 1] = {rho, rho * u, p / gm1 + 0.5 * rho * u * u};
    }

    auto integrate = [&](const std::vector<Vec3>& A, double& M, double& Pmom, double& Esum) {
        M = Pmom = Esum = 0.0;
        for (int i = 0; i < nx; ++i) { M += A[i + 1][0]; Pmom += A[i + 1][1]; Esum += A[i + 1][2]; }
        M *= dx; Pmom *= dx; Esum *= dx;
    };

    RunResult res;
    res.preset = cfg.preset;
    res.nx = nx;
    integrate(U, res.mass_init, res.mom_init, res.energy_init);

    double t = 0.0;
    int steps = 0;
    while (t < cfg.t_end - 1e-14 && steps < cfg.max_steps) {
        double smax = 1e-6;
        for (int i = 0; i < nx; ++i) {
            double rho = std::max(1e-6, U[i + 1][0]);
            double u = U[i + 1][1] / rho;
            double p = std::max(1e-6, gm1 * (U[i + 1][2] - 0.5 * U[i + 1][1] * u));
            smax = std::max(smax, std::fabs(u) + std::sqrt(gamma * p / rho));
        }
        double dt = std::min(cfg.cfl * dx / smax, cfg.t_end - t);
        double lam = dt / dx;

        if (cfg.bc_left == BC::Periodic) U[0] = U[nx];
        else U[0] = U[1];
        if (cfg.bc_right == BC::Periodic) U[nx + 1] = U[1];
        else U[nx + 1] = U[nx];

        for (int i = 1; i <= nx; ++i) {
            Vec3 FL = flux_of(U[i - 1], gm1);
            Vec3 FC = flux_of(U[i], gm1);
            Vec3 FR = flux_of(U[i + 1], gm1);
            for (int m = 0; m < 3; ++m) {
                double f_plus = 0.5 * (FC[m] + FR[m]) - 0.5 * smax * (U[i + 1][m] - U[i][m]);
                double f_minus = 0.5 * (FL[m] + FC[m]) - 0.5 * smax * (U[i][m] - U[i - 1][m]);
                Un[i][m] = U[i][m] - lam * (f_plus - f_minus);
            }
            if (Un[i][0] < 1e-5) Un[i][0] = 1e-5;
            double u = Un[i][1] / Un[i][0];
            double p = gm1 * (Un[i][2] - 0.5 * Un[i][1] * u);
            if (p < 1e-5) Un[i][2] = 1e-5 / gm1 + 0.5 * Un[i][1] * u;
        }
        U.swap(Un);
        t += dt;
        ++steps;
    }

    res.steps = steps;
    res.t = t;
    integrate(U, res.mass_final, res.mom_final, res.energy_final);
    res.mass_rel_err = std::fabs(res.mass_final - res.mass_init) / std::max(1e-30, std::fabs(res.mass_init));
    res.energy_rel_err = std::fabs(res.energy_final - res.energy_init) / std::max(1e-30, std::fabs(res.energy_init));
    res.mom_abs_err = std::fabs(res.mom_final - res.mom_init);
    res.min_rho = 1e300; res.min_p = 1e300; res.max_rho = -1e300;
    double hf_min = 1e300, hf_max = -1e300; bool hf_has = false;
    double l1_rho = 0, l1_p = 0;
    uint64_t h = 14695981039346656037ULL;
    std::ofstream dump;
    if (!dump_path.empty()) { dump.open(dump_path); dump << std::setprecision(15) << "x,rho,u,p\n"; }
    for (int i = 0; i < nx; ++i) {
        double x = cfg.xmin + (i + 0.5) * dx;
        double rho = U[i + 1][0], u = U[i + 1][1] / rho, p = pressure_of(U[i + 1], gm1);
        res.min_rho = std::min(res.min_rho, rho);
        res.min_p = std::min(res.min_p, p);
        res.max_rho = std::max(res.max_rho, rho);
        if (x >= 0.5 && x <= 2.4) { hf_has = true; hf_min = std::min(hf_min, rho); hf_max = std::max(hf_max, rho); }
        if (cfg.preset == "sod" && std::fabs(gamma - 1.4) < 1e-12) {
            double erho, eu, ep; exact_sod_sample(x, t, gamma, erho, eu, ep);
            l1_rho += std::fabs(rho - erho) * dx; l1_p += std::fabs(p - ep) * dx;
        }
        h = fnv1a_double(h, rho); h = fnv1a_double(h, u); h = fnv1a_double(h, p);
        if (dump) dump << x << "," << rho << "," << u << "," << p << "\n";
    }
    res.highfreq_span = hf_has ? (hf_max - hf_min) : 0.0;
    res.l1_rho_sod = l1_rho; res.l1_p_sod = l1_p;
    double sym_err = 0.0;
    for (int i = 0; i < nx / 2; ++i) {
        sym_err = std::max(sym_err, std::fabs(U[i + 1][0] - U[nx - i][0]));
        sym_err = std::max(sym_err, std::fabs(U[i + 1][1] + U[nx - i][1]));
        sym_err = std::max(sym_err, std::fabs(U[i + 1][2] - U[nx - i][2]));
    }
    res.sym_err = sym_err;
    std::ostringstream oss; oss << std::hex << std::setfill('0') << std::setw(16) << h;
    res.digest = oss.str();
    return res;
}

void print_result_json(const RunResult& r) {
    std::cout << std::setprecision(15)
              << "{\"ok\":" << (r.ok ? "true" : "false")
              << ",\"preset\":\"" << r.preset << "\""
              << ",\"steps\":" << r.steps << ",\"t\":" << r.t << ",\"nx\":" << r.nx
              << ",\"min_rho\":" << r.min_rho << ",\"min_p\":" << r.min_p << ",\"max_rho\":" << r.max_rho
              << ",\"mass_init\":" << r.mass_init << ",\"mass_final\":" << r.mass_final << ",\"mass_rel_err\":" << r.mass_rel_err
              << ",\"energy_init\":" << r.energy_init << ",\"energy_final\":" << r.energy_final << ",\"energy_rel_err\":" << r.energy_rel_err
              << ",\"mom_init\":" << r.mom_init << ",\"mom_final\":" << r.mom_final << ",\"mom_abs_err\":" << r.mom_abs_err
              << ",\"sym_err\":" << r.sym_err << ",\"highfreq_span\":" << r.highfreq_span
              << ",\"l1_rho_sod\":" << r.l1_rho_sod << ",\"l1_p_sod\":" << r.l1_p_sod
              << ",\"digest\":\"" << r.digest << "\"}\n";
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run") {
        if (argc < 3) return 2;
        std::string dump_path;
        for (int i = 3; i + 1 < argc; ++i) if (std::string(argv[i]) == "--dump") dump_path = argv[i + 1];
        CaseConfig cfg;
        if (!load_case(argv[2], cfg)) return 1;
        RunResult r = solve_case(cfg, dump_path);
        print_result_json(r);
        return r.ok ? 0 : 1;
    } else if (mode == "bench") {
        auto t0 = std::chrono::steady_clock::now();
        CaseConfig c1; c1.preset = "shu_osher"; apply_preset_defaults(c1); c1.nx = 1000;
        RunResult r1 = solve_case(c1, "");
        CaseConfig c2; c2.preset = "blast_sym"; apply_preset_defaults(c2); c2.nx = 400;
        RunResult r2 = solve_case(c2, "");
        double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        std::cout << std::setprecision(15)
                  << "{\"ok\":false,\"seconds\":" << sec
                  << ",\"shu_steps\":" << r1.steps << ",\"shu_highfreq_span\":" << r1.highfreq_span
                  << ",\"shu_min_p\":" << r1.min_p
                  << ",\"blast_mass_rel_err\":" << r2.mass_rel_err
                  << ",\"blast_energy_rel_err\":" << r2.energy_rel_err
                  << ",\"blast_sym_err\":" << r2.sym_err
                  << ",\"digest\":\"" << r1.digest << "\"}\n";
        return 1;
    }
    return 2;
}
