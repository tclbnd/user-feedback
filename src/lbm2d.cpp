#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_set>
#include <vector>

namespace {
constexpr int directions = 9;
constexpr std::array<int, directions> cx{0, 1, 0, -1, 0, 1, -1, -1, 1};
constexpr std::array<int, directions> cy{0, 0, 1, 0, -1, 1, 1, -1, -1};
constexpr std::array<int, directions> opposite{0, 3, 4, 1, 2, 7, 8, 5, 6};
constexpr std::array<double, directions> weight{
    4.0/9, 1.0/9, 1.0/9, 1.0/9, 1.0/9, 1.0/36, 1.0/36, 1.0/36, 1.0/36
};

enum class Scenario { rest, shear, cavity, channel, cylinder };
struct Circle { double x, y, radius; };
struct Config {
    Scenario scenario = Scenario::rest;
    int nx = 32, ny = 16, steps = 100;
    bool trt = true, field = false;
    double tau = 0.9, magic = 3.0/16, rho0 = 1;
    double amplitude = 0.035, lid = 0.05, force = 0.0001, inlet = 0.03, outlet = 1;
    std::vector<Circle> circles;
};

void validate(Config& cfg) {
    if (cfg.nx < 4 || cfg.nx > 1024 || cfg.ny < 4 || cfg.ny > 1024 ||
        cfg.steps < 0 || cfg.steps > 100000 || !(cfg.tau >= 0.55 && cfg.tau <= 2) ||
        !(cfg.magic >= 0.01 && cfg.magic <= 1) || !(cfg.rho0 >= 0.8 && cfg.rho0 <= 1.2) ||
        !(std::abs(cfg.amplitude) <= 0.12 && std::abs(cfg.lid) <= 0.12 &&
          std::abs(cfg.inlet) <= 0.12) || !(cfg.outlet >= 0.8 && cfg.outlet <= 1.2) ||
        !(std::abs(cfg.force) <= 0.01)) {
        throw std::runtime_error("parameter outside supported range");
    }
    if (cfg.scenario == Scenario::channel &&
        std::abs(cfg.force) * cfg.ny * cfg.ny / (8 * ((cfg.tau - 0.5) / 3)) > 0.15) {
        throw std::runtime_error("channel speed outside supported range");
    }
    if (cfg.scenario == Scenario::cylinder && cfg.circles.empty()) {
        cfg.circles.push_back({static_cast<double>(cfg.nx/3), static_cast<double>(cfg.ny/2),
                               std::max(0.5, std::min(cfg.nx - 3, cfg.ny - 3) / 6.0)});
    }
    if ((cfg.scenario != Scenario::cylinder && !cfg.circles.empty()) || cfg.circles.size() > 64) {
        throw std::runtime_error("circles require a cylinder case");
    }
    for (const auto& c : cfg.circles) {
        if (!(c.radius > 0 && c.x - c.radius > 0 && c.x + c.radius < cfg.nx - 1 &&
             c.y - c.radius > 0 && c.y + c.radius < cfg.ny - 1)) {
            throw std::runtime_error("circle must lie inside the boundary rows and columns");
        }
    }
}

Config read_case(const char* path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("cannot open case file");
    Config cfg;
    std::unordered_set<std::string> seen;
    std::string line;
    int number = 0;
    while (std::getline(in, line)) {
        ++number;
        const auto comment = line.find('#');
        std::istringstream row(line.substr(0, comment));
        std::string key, token;
        if (!(row >> key)) continue;
        if (key != "circle" && !seen.insert(key).second) {
            throw std::runtime_error("duplicate key on line " + std::to_string(number));
        }
        if (key == "scenario") {
            row >> token;
            if (token == "rest") cfg.scenario = Scenario::rest;
            else if (token == "shear") cfg.scenario = Scenario::shear;
            else if (token == "cavity") cfg.scenario = Scenario::cavity;
            else if (token == "channel") cfg.scenario = Scenario::channel;
            else if (token == "cylinder") cfg.scenario = Scenario::cylinder;
            else throw std::runtime_error("unknown scenario on line " + std::to_string(number));
        } else if (key == "collision") {
            row >> token;
            if (token != "bgk" && token != "trt") throw std::runtime_error("unknown collision");
            cfg.trt = token == "trt";
        } else if (key == "nx") row >> cfg.nx;
        else if (key == "ny") row >> cfg.ny;
        else if (key == "steps") row >> cfg.steps;
        else if (key == "tau") row >> cfg.tau;
        else if (key == "magic") row >> cfg.magic;
        else if (key == "rho0") row >> cfg.rho0;
        else if (key == "amplitude") row >> cfg.amplitude;
        else if (key == "lid") row >> cfg.lid;
        else if (key == "force") row >> cfg.force;
        else if (key == "inlet") row >> cfg.inlet;
        else if (key == "outlet") row >> cfg.outlet;
        else if (key == "field") row >> cfg.field;
        else if (key == "circle") {
            Circle c{};
            row >> c.x >> c.y >> c.radius;
            cfg.circles.push_back(c);
        } else throw std::runtime_error("unknown key on line " + std::to_string(number));
        if (row.fail() || row >> token) {
            throw std::runtime_error("invalid value on line " + std::to_string(number));
        }
    }
    if (in.bad()) throw std::runtime_error("cannot read case file");
    validate(cfg);
    return cfg;
}

// The populations are stored relative to the unit-density rest state.
using Cell = std::array<double, directions>;

double density_delta(const Cell& f) {
    return f[0] + ((f[1]+f[3]) + (f[2]+f[4])) + ((f[5]+f[7]) + (f[6]+f[8]));
}
double momentum_x(const Cell& f) { return (f[1]-f[3]) + (f[5]-f[7]) + (f[8]-f[6]); }
double momentum_y(const Cell& f) { return (f[2]-f[4]) + (f[5]-f[7]) + (f[6]-f[8]); }

struct Link {
    int cell = -1;
    int direction = 0;
    bool wall = false;
    double moving = 0;
};

struct EdgeCell {
    int cell;
    std::array<Link, directions> links;
};

struct Span { int first, last; };

struct Sum {
    long double value = 0;
    long double residual = 0;

    void add(long double term) {
        const long double corrected = term-residual;
        const long double next = value+corrected;
        residual = (next-value)-corrected;
        value = next;
    }
};

struct Result {
    int fluid = 0;
    long double mass = 0, delta = 0, px = 0, py = 0;
    double max_speed = 0, density_error = 0, profile_error = 0;
};

class Solver {
public:
    explicit Solver(const Config& cfg)
        : config(cfg), solid(cfg.nx * cfg.ny), current(solid.size()),
          omega(1/cfg.tau), omega_odd(1/(0.5+cfg.magic/(cfg.tau-0.5))) {
        for (int q = 0; q < directions; ++q) offset[q] = cx[q] + cfg.nx*cy[q];
        initialize();
        build_links();
        initial = measure();
    }

    void advance() {
        const bool forced = config.scenario == Scenario::channel && config.force != 0;
        if (config.trt && forced) integrate<true, true>();
        else if (config.trt) integrate<true, false>();
        else if (forced) integrate<false, true>();
        else integrate<false, false>();
    }

    Result measure() const {
        Result r;
        Sum mass_delta;
        for (int y = 0; y < config.ny; ++y) {
            const double height = y + 0.5;
            const double exact = config.force * height * (config.ny-height) /
                                 (2 * ((config.tau - 0.5)/3));
            for (int x = 0; x < config.nx; ++x) {
                const int i = x + y * config.nx;
                if (solid[i]) continue;
                const auto& f = current[i];
                const double delta = density_delta(f);
                const double rho = 1 + delta;
                const double jx = momentum_x(f) + rho * acceleration()/2;
                const double jy = momentum_y(f);
                if (!(rho > 0 && std::isfinite(rho) && std::isfinite(jx) && std::isfinite(jy))) {
                    throw std::runtime_error("non-finite or nonpositive flow state");
                }
                ++r.fluid;
                mass_delta.add(static_cast<long double>(delta) - (config.rho0-1));
                r.px += static_cast<long double>(jx);
                r.py += static_cast<long double>(jy);
                r.max_speed = std::max(r.max_speed, std::hypot(jx/rho, jy/rho));
                r.density_error = std::max(r.density_error, std::abs(rho-config.rho0));
                if (config.scenario == Scenario::channel) {
                    r.profile_error = std::max(r.profile_error, std::abs(jx/rho-exact));
                }
            }
        }
        r.delta = mass_delta.value;
        r.mass = r.fluid * static_cast<long double>(config.rho0) + r.delta;
        return r;
    }

    long double mass_error(const Result& r) const {
        return std::abs(r.delta - initial.delta);
    }

    long double balance_error(const Result& r) const {
        return std::abs((r.delta - initial.delta) - (flux_in.value-flux_out.value));
    }

    void print_summary(std::ostream& out, const Result& r) const {
        out << "\"nx\":" << config.nx << ",\"ny\":" << config.ny
            << ",\"steps\":" << config.steps << ",\"fluid\":" << r.fluid
            << ",\"solid\":" << solid.size()-r.fluid
            << ",\"mass0\":" << initial.mass << ",\"mass\":" << r.mass
            << ",\"mass_error\":" << mass_error(r) << ",\"mass_balance_error\":" << balance_error(r)
            << ",\"flux_in\":" << flux_in.value << ",\"flux_out\":" << flux_out.value
            << ",\"wall_links\":" << wall_links << ",\"wall_leak\":" << wall_leak
            << ",\"momentum_x\":" << r.px << ",\"momentum_y\":" << r.py
            << ",\"max_speed\":" << r.max_speed << ",\"max_density_delta\":" << r.density_error
            << ",\"profile_error\":";
        if (config.scenario == Scenario::channel) out << r.profile_error;
        else out << "null";
    }

    void print_field(std::ostream& out) const {
        out << ",\"cells\":[";
        for (std::size_t i = 0; i < current.size(); ++i) {
            if (i != 0) out << ',';
            if (solid[i]) {
                out << "null";
            } else {
                const double rho = 1 + density_delta(current[i]);
                out << '[' << rho << ',' << momentum_x(current[i])/rho + acceleration()/2
                    << ',' << momentum_y(current[i])/rho << ']';
            }
        }
        out << ']';
    }

private:
    Config config;
    std::vector<unsigned char> solid;
    std::vector<Cell> current;
    std::vector<Span> bulk;
    std::vector<EdgeCell> edges;
    std::array<int, directions> offset{};
    const double omega, omega_odd;
    Result initial;
    int wall_links = 0;
    double wall_leak = 0;
    Sum flux_in, flux_out;

    double acceleration() const { return config.scenario == Scenario::channel ? config.force : 0; }

    void initialize() {
        for (int y = 0; y < config.ny; ++y) {
            const double ux = config.scenario == Scenario::shear
                ? config.amplitude * std::sin(2 * std::acos(-1.0) * y / config.ny)
                : -acceleration()/2;
            for (int x = 0; x < config.nx; ++x) {
                const int i = x + y * config.nx;
                for (const auto& c : config.circles) {
                    const double dx = x-c.x, dy = y-c.y;
                    if (dx*dx + dy*dy <= c.radius*c.radius) solid[i] = true;
                }
                if (solid[i]) continue;
                for (int q = 0; q < directions; ++q) {
                    const double u = cx[q]*ux;
                    current[i][q] = weight[q] * ((config.rho0-1) +
                        config.rho0*(3*u + 4.5*u*u - 1.5*ux*ux));
                }
            }
        }
    }

    static int wrap(int n, int size) { return (n+size)%size; }

    void build_links() {
        const bool periodic_y = config.scenario == Scenario::rest || config.scenario == Scenario::shear;
        const bool periodic_x = periodic_y || config.scenario == Scenario::channel;
        const bool open = config.scenario == Scenario::cylinder;
        for (int y = 0; y < config.ny; ++y) {
            for (int x = 0; x < config.nx; ++x) {
                const int i = x + y * config.nx;
                if (solid[i]) continue;
                EdgeCell edge{i, {}};
                bool regular = true;
                for (int q = 0; q < directions; ++q) {
                    const int tx = x+cx[q], ty = y+cy[q];
                    const bool outside_x = tx < 0 || tx >= config.nx;
                    const bool outside_y = ty < 0 || ty >= config.ny;
                    const int dest = wrap(tx, config.nx) + wrap(ty, config.ny)*config.nx;
                    auto& link = edge.links[q];
                    if ((!periodic_y && outside_y) ||
                        (!periodic_x && outside_x && !open) ||
                        ((!outside_x || periodic_x) && (!outside_y || periodic_y) && solid[dest])) {
                        const bool lid = config.scenario == Scenario::cavity &&
                                         ty == config.ny && x > 0 && x < config.nx-1;
                        link = {i, opposite[q], true, lid ? -6*weight[q]*cx[q]*config.lid : 0};
                        ++wall_links;
                        regular = false;
                    } else if (open && outside_x) {
                        regular = false;
                    } else {
                        link = {dest, q, false, 0};
                        regular = regular && dest == i+offset[q];
                    }
                }
                if (!regular) edges.push_back(edge);
                else if (!bulk.empty() && bulk.back().last == i) ++bulk.back().last;
                else bulk.push_back({i, i+1});
            }
        }
    }

    template<int A, int B, bool TwoRates, bool Forced>
    void collide_pair(const Cell& f, Cell& post, double projection, double common,
                      double linear, double quadratic, double fx, double ux) const {
        const double eq_even = common + quadratic*projection*projection;
        const double eq_odd = linear*projection;
        double source_even = 0, source_odd = 0;
        if constexpr (Forced) {
            source_even = (1-omega/2) * fx * (9*projection*cx[A] - 3*ux);
            source_odd = (1-(TwoRates ? omega_odd : omega)/2) * (3*fx*cx[A]);
        }
        if constexpr (TwoRates) {
            const double even = omega*(weight[A]*eq_even - (f[A]+f[B])/2) + weight[A]*source_even;
            const double odd = omega_odd*(weight[A]*eq_odd - (f[A]-f[B])/2) + weight[A]*source_odd;
            post[A] = f[A] + even + odd;
            post[B] = f[B] + even - odd;
        } else {
            post[A] = f[A] + omega*(weight[A]*(eq_even+eq_odd)-f[A]) +
                      weight[A]*(source_even+source_odd);
            post[B] = f[B] + omega*(weight[A]*(eq_even-eq_odd)-f[B]) +
                      weight[A]*(source_even-source_odd);
        }
    }

    template<bool TwoRates, bool Forced>
    double collide(const Cell& f, Cell& post) const {
        const double delta = density_delta(f);
        const double rho = 1+delta;
        const double inv_rho = 1/rho;
        const double ux = momentum_x(f)*inv_rho + (Forced ? config.force/2 : 0);
        const double uy = momentum_y(f)*inv_rho;
        const double common = delta - 1.5*rho*(ux*ux+uy*uy);
        const double linear = 3*rho, quadratic = 4.5*rho;
        const double fx = Forced ? rho*config.force : 0;
        collide_pair<1,3,TwoRates,Forced>(f, post, ux, common, linear, quadratic, fx, ux);
        collide_pair<2,4,TwoRates,Forced>(f, post, uy, common, linear, quadratic, fx, ux);
        collide_pair<5,7,TwoRates,Forced>(f, post, ux+uy, common, linear, quadratic, fx, ux);
        collide_pair<6,8,TwoRates,Forced>(f, post, uy-ux, common, linear, quadratic, fx, ux);
        // Close the zeroth moment locally before streaming.
        post[0] = delta - density_delta(post);
        return rho;
    }

    void open_face(Cell& f, int y, bool left) {
        const int axis_in = left ? 1 : 3, axis_out = left ? 3 : 1;
        const int up_in = left ? 5 : 6, down_in = left ? 8 : 7;
        const int up_out = left ? 6 : 5, down_out = left ? 7 : 8;
        const double away = f[axis_out] + f[up_out] + f[down_out];
        const double base = (f[0]+f[2]+f[4]) + 2*away;
        const double j = left ? (1+base)*config.inlet/(1-config.inlet)
                              : (config.outlet-1)-base;
        const double incoming = away+j;
        const double tangent = (f[2]-f[4]) + (f[up_out]-f[down_out]);
        double received;
        if (y == 0) {
            f[down_in] = std::numeric_limits<double>::quiet_NaN();
            f[up_in] = f[down_in] - tangent;
            f[axis_in] = incoming - f[up_in] - f[down_in];
            received = f[axis_in] + f[up_in];
        } else if (y == config.ny-1) {
            f[up_in] = std::numeric_limits<double>::quiet_NaN();
            f[down_in] = tangent + f[up_in];
            f[axis_in] = incoming - f[up_in] - f[down_in];
            received = f[axis_in] + f[down_in];
        } else {
            f[axis_in] = f[axis_out] + (2.0/3)*j;
            const double diagonals = incoming-f[axis_in];
            f[up_in] = (diagonals-tangent)/2;
            f[down_in] = (diagonals+tangent)/2;
            received = f[axis_in] + f[up_in] + f[down_in];
        }
        // Each face gains and loses the same set of reference weights.
        if (left) flux_in.add(received);
        else flux_out.add(-received);
    }

    template<bool TwoRates, bool Forced>
    void integrate() {
        for (int step = 0; step < config.steps; ++step) {
            for (const auto span : bulk) {
                for (int i = span.first; i < span.last; ++i) {
                    Cell post{};
                    collide<TwoRates, Forced>(current[i], post);
                    current[i] = post;
                }
            }
            for (const auto& edge : edges) {
                Cell post{};
                collide<TwoRates, Forced>(current[edge.cell], post);
                current[edge.cell] = post;
            }
            for (const auto span : bulk) {
                for (int i = span.first; i < span.last; ++i) {
                    for (int q = 1; q < directions; ++q) current[i+offset[q]][q] = current[i][q];
                }
            }
            for (const auto& edge : edges) {
                const double rho = 1+density_delta(current[edge.cell]);
                for (int q = 1; q < directions; ++q) {
                    const auto& link = edge.links[q];
                    const double outgoing = current[edge.cell][q];
                    if (link.wall) {
                        const double correction = link.moving*rho;
                        const double reflected = q < 5 || correction != 0 ? outgoing + correction : 0;
                        current[link.cell][link.direction] = reflected;
                        wall_leak = std::max(wall_leak, std::abs((reflected-outgoing)-correction));
                    } else if (link.cell < 0) {
                        if (cx[q] < 0) flux_in.add(-outgoing);
                        else flux_out.add(outgoing);
                    } else {
                        current[link.cell][link.direction] = outgoing;
                    }
                }
            }
            if (config.scenario == Scenario::cylinder) {
                for (int y = 0; y < config.ny; ++y) {
                    open_face(current[y*config.nx], y, true);
                    open_face(current[(y+1)*config.nx-1], y, false);
                }
            }
        }
    }
};

int bench() {
    Config open;
    open.scenario = Scenario::cylinder;
    open.nx = 160;
    open.ny = 80;
    open.steps = 1200;
    open.circles = {{37, 39.5, 9}, {76, 23, 7}, {108, 54, 10}, {132, 34, 6}};
    Config channel;
    channel.scenario = Scenario::channel;
    channel.nx = 40;
    channel.ny = 12;
    channel.steps = 1200;
    channel.force = 0.00016;
    Solver flow(open);
    Solver calibration(channel);
    const auto start = std::chrono::steady_clock::now();
    flow.advance();
    calibration.advance();
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
    const Result open_result = flow.measure(), closed_result = calibration.measure();
    const bool ok = flow.balance_error(open_result) <= 1e-12L &&
                    calibration.mass_error(closed_result) <= 1e-12L &&
                    closed_result.profile_error <= 1e-4 && seconds <= 0.70;
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"seconds\":" << seconds
              << ",\"obstacles\":" << open.circles.size() << ",\"open\":{";
    flow.print_summary(std::cout, open_result);
    std::cout << "},\"channel\":{";
    calibration.print_summary(std::cout, closed_result);
    std::cout << "}}\n";
    return ok ? 0 : 1;
}
} // namespace

int main(int argc, char** argv) {
    std::cout << std::setprecision(17);
    try {
        if (argc == 2 && std::string(argv[1]) == "bench") return bench();
        if (argc == 3 && std::string(argv[1]) == "run") {
            const Config cfg = read_case(argv[2]);
            Solver solver(cfg);
            solver.advance();
            const auto result = solver.measure();
            std::cout << '{';
            solver.print_summary(std::cout, result);
            if (cfg.field) solver.print_field(std::cout);
            std::cout << "}\n";
            return 0;
        }
        std::cerr << "usage: lbm2d run <case.txt> | lbm2d bench\n";
        return 2;
    } catch (const std::exception& exc) {
        std::cerr << "lbm2d: " << exc.what() << '\n';
        return 2;
    }
}
