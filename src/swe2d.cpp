#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_set>
#include <vector>
#include <sys/resource.h>

namespace {
constexpr double gravity = 9.81;
constexpr double default_cfl = 0.44;

struct State {
    double h, hu, hv;
};

struct Case {
    std::string scenario;
    int nx = 48, ny = 32, steps = 100;
    double dx = 0.1, dy = 0.1, max_dt = 0.05, cfl = default_cfl;
    bool field = false, trace = false, open = false;
    std::vector<double> bed;
    std::vector<State> initial;
};

void require(bool condition, const std::string& message) {
    if (!condition) throw std::invalid_argument(message);
}

bool bounded(double value, double low, double high) {
    return std::isfinite(value) && low <= value && value <= high;
}

std::size_t cell_count(const Case& c) {
    return static_cast<std::size_t>(c.nx) * c.ny;
}

void validate(const Case& c) {
    require(c.nx >= 1 && c.nx <= 512 && c.ny >= 1 && c.ny <= 512, "grid outside 1..512");
    require(c.steps >= 0 && c.steps <= 20000, "steps outside 0..20000");
    require(bounded(c.dx, 1e-6, 1e6) && bounded(c.dy, 1e-6, 1e6), "invalid cell spacing");
    require(bounded(c.max_dt, 1e-9, 1) && bounded(c.cfl, 1e-6, default_cfl), "invalid time control");
}

bool read_flag(std::istream& line) {
    int flag = -1;
    require(static_cast<bool>(line >> flag) && (flag == 0 || flag == 1), "flag must be 0 or 1");
    return flag == 1;
}

void generate(Case& c) {
    require(c.scenario == "lake_at_rest" || c.scenario == "dam_break_dry" ||
            c.scenario == "wet_dry_shore" || c.scenario == "radial_dam" ||
            c.scenario == "open_outflow", "unknown scenario");
    c.bed.reserve(cell_count(c));
    c.initial.reserve(cell_count(c));
    const double radius_unit = std::min(c.nx * c.dx, c.ny * c.dy);
    for (int j = 0; j < c.ny; ++j) {
        for (int i = 0; i < c.nx; ++i) {
            const double x = (2.0 * i + 1 - c.nx) / c.nx;
            const double y = (2.0 * j + 1 - c.ny) / c.ny;
            double z = 0, h = 0, u = 0;
            if (c.scenario == "lake_at_rest") {
                const double island = (x + 0.25) * (x + 0.25) + (y - 0.13) * (y - 0.13);
                z = 0.16 * std::sin(7 * x - 3 * y) + 0.09 * std::cos(8 * y)
                    + (island < 0.12 ? 0.82 : 0.0) + (x > 0.45 && std::abs(y) < 0.4 ? 1.4 : 0.0);
                h = std::max(0.0, 1.0 - z);
            } else if (c.scenario == "dam_break_dry") {
                z = 0.06 * std::sin(8 * x) * std::cos(5 * y)
                    + (x > 0.07 && x < 0.29 ? 0.12 : 0.0);
                h = x < -0.18 ? 1.6 - z : 0.0;
            } else if (c.scenario == "wet_dry_shore") {
                z = 0.63 + 0.61 * x + 0.05 * std::cos(7 * y);
                h = x < -0.45 ? 1.12 - z : (x < 0.5 ? 1e-10 : 0.0);
            } else if (c.scenario == "radial_dam") {
                const double xx = (2.0 * i + 1 - c.nx) * c.dx / radius_unit;
                const double yy = (2.0 * j + 1 - c.ny) * c.dy / radius_unit;
                h = xx * xx + yy * yy < 0.31 * 0.31 ? 1.8 : 0.23;
            } else {
                h = 0.75 + (x < -0.25 ? 0.45 : 0.0);
                u = 0.6;
            }
            c.bed.push_back(z);
            c.initial.push_back({h, h * u, 0});
        }
    }
}

Case read_case(const char* path) {
    std::ifstream input(path);
    require(static_cast<bool>(input), "cannot open case");
    Case c;
    std::unordered_set<std::string> seen;
    bool cells = false;
    std::string text;
    while (std::getline(input, text)) {
        const auto comment = text.find('#');
        if (comment != std::string::npos) text.resize(comment);
        std::istringstream line(text);
        std::string key, extra;
        if (!(line >> key)) continue;
        if (cells) {
            require(c.bed.size() < cell_count(c), "too many cell rows");
            line.seekg(0);
            double z, h, u, v;
            require(static_cast<bool>(line >> z >> h >> u >> v) && !(line >> extra), "expected z h u v");
            require(bounded(z, -1e9, 1e9) && bounded(h, 0, 1e6) &&
                    bounded(u, -1e4, 1e4) && bounded(v, -1e4, 1e4), "cell value out of range");
            c.bed.push_back(z);
            c.initial.push_back(h > 0 ? State{h, h * u, h * v} : State{});
            continue;
        }
        require(seen.insert(key).second, "duplicate directive: " + key);
        bool valid = true;
        if (key == "scenario") valid = static_cast<bool>(line >> c.scenario);
        else if (key == "grid") valid = static_cast<bool>(line >> c.nx >> c.ny);
        else if (key == "spacing") valid = static_cast<bool>(line >> c.dx >> c.dy);
        else if (key == "steps") valid = static_cast<bool>(line >> c.steps);
        else if (key == "max_dt") valid = static_cast<bool>(line >> c.max_dt);
        else if (key == "cfl") valid = static_cast<bool>(line >> c.cfl);
        else if (key == "field") c.field = read_flag(line);
        else if (key == "trace") c.trace = read_flag(line);
        else if (key == "boundary") {
            std::string kind;
            line >> kind;
            valid = kind == "reflect" || kind == "open_right";
            c.open = kind == "open_right";
        } else if (key == "cells") {
            validate(c);
            require(c.scenario == "custom" && seen.count("grid"), "cells require custom scenario and grid");
            c.bed.reserve(cell_count(c));
            c.initial.reserve(cell_count(c));
            cells = true;
        } else {
            throw std::invalid_argument("unknown directive: " + key);
        }
        require(valid && !(line >> extra), "invalid directive: " + key);
    }
    validate(c);
    require(!c.scenario.empty(), "missing scenario");
    if (c.scenario == "custom") {
        require(cells && c.initial.size() == cell_count(c), "incomplete cell grid");
    } else {
        if (!seen.count("boundary")) c.open = c.scenario == "open_outflow";
        generate(c);
    }
    return c;
}

struct Primitive {
    double h, u, v, wave;
};

Primitive primitive(const State& q) {
    if (q.h == 0) return {};
    return {q.h, q.hu / q.h, q.hv / q.h, std::sqrt(gravity * q.h)};
}

std::vector<double> physical_flux(const Primitive& p) {
    const double discharge = p.h * p.u;
    return {discharge, discharge * p.u + 0.5 * gravity * p.h * p.h, discharge * p.v};
}

std::vector<double> flux(Primitive l, Primitive r) {
    const auto fl = physical_flux(l);
    const auto fr = physical_flux(r);
    const std::vector<double> ql{l.h, l.h * l.u, l.h * l.v};
    const std::vector<double> qr{r.h, r.h * r.u, r.h * r.v};
    const double speed = std::max(std::abs(l.u) + l.wave, std::abs(r.u) + r.wave);
    std::vector<double> result(3);
    for (int component = 0; component < 3; ++component) {
        result[component] = 0.5 * (fl[component] + fr[component] - speed * (qr[component] - ql[component]));
    }
    return result;
}

Primitive oriented(const State& s, bool y) {
    auto p = primitive(s);
    if (y) std::swap(p.u, p.v);
    return p;
}

void sweep(const Case& c, std::vector<State>& q, double dt, bool y, double& discharge) {
    auto next = q;
    const int stride = y ? c.nx : 1;
    const int extent = y ? c.ny : c.nx;
    const double spacing = y ? c.dy : c.dx;
    const double scale = dt / spacing;
    // Stage the two oriented fluxes before applying the sweep.
    std::map<int, std::vector<double>> low_fluxes, high_fluxes;
    for (int j = 0; j < c.ny; ++j) {
        for (int i = 0; i < c.nx; ++i) {
            const int k = j * c.nx + i, pos = y ? j : i;
            const int prev = pos == 0 ? k : k - stride;
            const int after = pos == extent - 1 ? k : k + stride;
            auto l = oriented(q[prev], y);
            const auto m = oriented(q[k], y);
            auto r = oriented(q[after], y);
            if (prev == k) l.u = -l.u;
            if (after == k && (y || !c.open || r.u < 0)) r.u = -r.u;
            low_fluxes.emplace(k, flux(l, m));
            high_fluxes.emplace(k, flux(m, r));
        }
    }
    for (int k = 0; k < static_cast<int>(q.size()); ++k) {
        const int pos = y ? k / c.nx : k % c.nx;
        const int prev = pos == 0 ? k : k - stride;
        const int after = pos == extent - 1 ? k : k + stride;
        const auto& low = low_fluxes.at(k);
        const auto& high = high_fluxes.at(k);
        if (!y && after == k) discharge += high[0];
        auto& s = next[k];
        s.h += scale * (low[0] - high[0]);
        const double force = 0.5 * gravity * q[k].h * (c.bed[after] - c.bed[prev]);
        const double normal = scale * (low[1] - high[1] - force);
        const double transverse = scale * (low[2] - high[2]);
        s.hu += y ? transverse : normal;
        s.hv += y ? normal : transverse;
    }
    q.swap(next);
}

struct Report {
    double initial_volume = 0, volume = 0, mass_error = 0, outflow = 0;
    double time = 0, dt_min = 0, dt_max = 0, cfl_max = 0;
    double min_h = 0, eta_error = 0, max_speed = 0;
    int wet_cells = 0;
    std::vector<std::array<double, 5>> trace;
};

void record(Report& r, double dt, double rate, double volume, double min_h, double lost, bool trace) {
    r.time += dt;
    r.dt_min = r.dt_min == 0 ? dt : std::min(r.dt_min, dt);
    r.dt_max = std::max(r.dt_max, dt);
    r.cfl_max = std::max(r.cfl_max, dt * rate);
    r.outflow += lost;
    r.volume = volume;
    r.min_h = std::min(r.min_h, min_h);
    const double scale = r.initial_volume > 0 ? r.initial_volume : 1.0;
    r.mass_error = std::max(r.mass_error, std::abs(volume + r.outflow - r.initial_volume) / scale);
    if (trace) r.trace.push_back({dt, rate, volume, min_h, r.outflow});
}

Report advance(const Case& c, std::vector<State>& q) {
    const int nx = c.nx, ny = c.ny;
    const double area = c.dx * c.dy;
    Report r;
    if (c.trace) r.trace.reserve(c.steps);
    r.min_h = std::numeric_limits<double>::infinity();
    for (int j = 0; j < ny; ++j) {
        double depth = 0;
        for (int i = 0; i < nx; ++i) {
            const double h = q[j * nx + i].h;
            depth += h;
            r.min_h = std::min(r.min_h, h);
        }
        r.initial_volume += depth;
    }
    r.initial_volume *= area;
    r.volume = r.initial_volume;

    for (int step = 0; step < c.steps; ++step) {
        double ax = 0, ay = 0;
        for (const auto& state : q) {
            const auto p = primitive(state);
            ax = std::max(ax, std::abs(p.u) + p.wave);
            ay = std::max(ay, std::abs(p.v) + p.wave);
        }
        const double rate = ax / c.dx + ay / c.dy;
        const double dt = c.max_dt;
        double discharge = 0;
        sweep(c, q, dt, false, discharge);
        sweep(c, q, dt, true, discharge);
        double total = 0, min_h = std::numeric_limits<double>::infinity();
        for (int j = 0; j < ny; ++j) {
            double depth = 0;
            for (int i = 0; i < nx; ++i) {
                auto& s = q[j * nx + i];
                if (!(s.h >= 0) || !std::isfinite(s.h) || !std::isfinite(s.hu) || !std::isfinite(s.hv)) {
                    throw std::runtime_error("nonphysical state at step " + std::to_string(step + 1));
                }
                if (s.h == 0) s.hu = s.hv = 0;
                min_h = std::min(min_h, s.h);
                depth += s.h;
            }
            total += depth;
        }
        record(r, dt, rate, total * area, min_h, dt * c.dy * discharge, c.trace);
    }
    return r;
}

std::string digest(const Case& c, const std::vector<State>& q) {
    static_assert(sizeof(double) == 8 && std::numeric_limits<double>::is_iec559);
    std::uint64_t hash = UINT64_C(14695981039346656037);
    for (std::size_t k = 0; k < q.size(); ++k) {
        for (double value : {c.bed[k], q[k].h, q[k].hu, q[k].hv}) {
            if (value == 0) value = 0;  // Canonicalize signed zero.
            std::uint64_t bits;
            std::memcpy(&bits, &value, sizeof(bits));
            for (int byte = 0; byte < 8; ++byte) {
                hash = (hash ^ (bits & 0xff)) * UINT64_C(1099511628211);
                bits >>= 8;
            }
        }
    }
    std::ostringstream hex;
    hex << std::hex << std::setw(16) << std::setfill('0') << hash;
    return hex.str();
}

double peak_rss_mib() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot measure peak RSS");
#ifdef __APPLE__
    return usage.ru_maxrss / 1048576.0;
#else
    return usage.ru_maxrss / 1024.0;
#endif
}

int solve(const Case& c, bool bench) {
    std::vector<State> q = c.initial;
    const auto start = std::chrono::steady_clock::now();
    Report r = advance(c, q);
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    for (std::size_t k = 0; k < q.size(); ++k) {
        const auto& s = q[k];
        r.eta_error = std::max(r.eta_error, std::abs(s.h - c.initial[k].h));
        if (s.h > 0) {
            ++r.wet_cells;
            r.max_speed = std::max({r.max_speed, std::abs(s.hu / s.h), std::abs(s.hv / s.h)});
        }
    }
    if (!std::isfinite(r.max_speed)) throw std::runtime_error("nonfinite velocity");
    const auto checksum = digest(c, q);
    const double rss = bench ? peak_rss_mib() : 0;
    std::cout << std::setprecision(17) << "{\"ok\":true,\"scenario\":\"" << c.scenario
              << "\",\"nx\":" << c.nx << ",\"ny\":" << c.ny << ",\"steps\":" << c.steps
              << ",\"time\":" << r.time << ",\"dt_min\":" << r.dt_min << ",\"dt_max\":" << r.dt_max
              << ",\"cfl_max\":" << r.cfl_max << ",\"initial_volume\":" << r.initial_volume
              << ",\"volume\":" << r.volume << ",\"outflow\":" << r.outflow
              << ",\"mass_error\":" << r.mass_error << ",\"min_h\":" << r.min_h
              << ",\"wet_cells\":" << r.wet_cells << ",\"eta_error\":" << r.eta_error
              << ",\"max_speed\":" << r.max_speed << ",\"digest\":\"" << checksum << '"';
    if (bench) std::cout << ",\"seconds\":" << seconds << ",\"rss_mib\":" << rss;
    if (c.trace) {
        std::cout << ",\"trace\":[";
        for (std::size_t k = 0; k < r.trace.size(); ++k) {
            const auto& t = r.trace[k];
            std::cout << (k ? ",[" : "[") << t[0] << ',' << t[1] << ',' << t[2] << ',' << t[3] << ',' << t[4] << ']';
        }
        std::cout << ']';
    }
    if (c.field) {
        std::cout << ",\"field\":[";
        for (std::size_t k = 0; k < q.size(); ++k) {
            const auto& s = q[k];
            std::cout << (k ? ",[" : "[") << c.bed[k] << ',' << s.h << ',' << s.hu << ',' << s.hv << ']';
        }
        std::cout << ']';
    }
    std::cout << "}\n";
    return 0;
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string(argv[1]) == "run") return solve(read_case(argv[2]), false);
        if (argc == 2 && std::string(argv[1]) == "bench") {
            Case c;
            c.scenario = "dam_break_dry";
            c.nx = c.ny = 128;
            c.steps = 250;
            c.dx = 0.08;
            c.dy = 0.095;
            c.max_dt = 0.0032;
            generate(c);
            return solve(c, true);
        }
        throw std::invalid_argument("usage: swe2d run CASE | swe2d bench");
    } catch (const std::invalid_argument& error) {
        std::cerr << "swe2d: " << error.what() << '\n';
        return 2;
    } catch (const std::exception& error) {
        std::cerr << "swe2d: " << error.what() << '\n';
        return 1;
    }
}
