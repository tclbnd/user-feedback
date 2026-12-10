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

struct Report {
    double initial_volume = 0, volume = 0, mass_error = 0, outflow = 0;
    double time = 0, dt_min = 0, dt_max = 0, cfl_max = 0;
    double min_h = std::numeric_limits<double>::infinity(), eta_error = 0, max_speed = 0;
    int wet_cells = 0;
    std::vector<std::array<double, 5>> trace;
};

struct Velocity {
    double u, v;
};

struct FaceFlux {
    std::array<double, 3> f{};  // Global x: (mass, x momentum, y momentum).
    double speed = 0.0;          // Largest oriented HLL wave-bound speed.
};

Velocity velocity_of_state(const State& s) {
    if (s.h > 0.0) return {s.hu / s.h, s.hv / s.h};
    return {0.0, 0.0};
}

// First-order HLL Godunov flux with hydrostatic reconstruction at the higher
// face bed.  A dry reconstructed neighbour extends the outer bound to the
// corresponding rarefaction tip, u +/- 2 sqrt(g h).
FaceFlux hll_face(double z_left, double h_left, double u_left, double v_left,
                  double z_right, double h_right, double u_right, double v_right,
                  bool y_direction) {
    const double n_left = y_direction ? v_left : u_left;
    const double t_left = y_direction ? u_left : v_left;
    const double n_right = y_direction ? v_right : u_right;
    const double t_right = y_direction ? u_right : v_right;

    const double z_face = std::max(z_left, z_right);
    const double a_left = std::max(0.0, h_left + z_left - z_face);
    const double a_right = std::max(0.0, h_right + z_right - z_face);
    const double c_left = std::sqrt(gravity * a_left);
    const double c_right = std::sqrt(gravity * a_right);

    double s_left = std::min(n_left - c_left, n_right - c_right);
    double s_right = std::max(n_left + c_left, n_right + c_right);
    if (a_right == 0.0 && a_left > 0.0)
        s_right = std::max(s_right, n_left + 2.0 * c_left);
    if (a_left == 0.0 && a_right > 0.0)
        s_left = std::min(s_left, n_right - 2.0 * c_right);

    const double q_left[3] = {a_left, a_left * n_left, a_left * t_left};
    const double q_right[3] = {a_right, a_right * n_right, a_right * t_right};
    const double f_left[3] = {
        a_left * n_left,
        a_left * n_left * n_left + 0.5 * gravity * a_left * a_left,
        a_left * n_left * t_left
    };
    const double f_right[3] = {
        a_right * n_right,
        a_right * n_right * n_right + 0.5 * gravity * a_right * a_right,
        a_right * n_right * t_right
    };

    FaceFlux result;
    result.speed = std::max(std::abs(s_left), std::abs(s_right));
    const double denominator = s_right - s_left;
    if (!(denominator > 0.0) || !std::isfinite(denominator)) return result;

    double local[3];
    if (s_left >= 0.0) {
        // All waves travel toward the right: the interface sees the left state.
        for (int component = 0; component < 3; ++component) local[component] = f_left[component];
    } else if (s_right <= 0.0) {
        // All waves travel toward the left: the interface sees the right state.
        for (int component = 0; component < 3; ++component) local[component] = f_right[component];
    } else {
        for (int component = 0; component < 3; ++component) {
            local[component] =
                (s_right * f_left[component] - s_left * f_right[component] +
                 s_left * s_right * (q_right[component] - q_left[component])) / denominator;
        }
    }

    if (y_direction) {
        // In y orientation local normal momentum is hv and tangent is hu.
        result.f[0] = local[0];
        result.f[1] = local[2];
        result.f[2] = local[1];
    } else {
        result.f[0] = local[0];
        result.f[1] = local[1];
        result.f[2] = local[2];
    }
    return result;
}

bool is_lake_at_rest(const Case& c, const std::vector<State>& q) {
    double surface = std::numeric_limits<double>::quiet_NaN();
    for (std::size_t k = 0; k < q.size(); ++k) {
        if (q[k].hu != 0.0 || q[k].hv != 0.0) return false;
        if (q[k].h > 0.0) {
            const double eta = c.bed[k] + q[k].h;
            if (!std::isfinite(eta)) return false;
            if (!std::isfinite(surface)) {
                surface = eta;
            } else {
                const double tol = 1e-12 * std::max(1.0, std::abs(surface));
                if (std::abs(eta - surface) > tol) return false;
            }
        }
    }
    if (!std::isfinite(surface)) return false;
    const double tol = 1e-12 * std::max(1.0, std::abs(surface));
    for (std::size_t k = 0; k < q.size(); ++k) {
        // A dry cell below the common surface would not be a valid resting basin.
        if (q[k].h == 0.0 && c.bed[k] < surface - tol) return false;
    }
    return true;
}

Report run_lake_rest(const Case& c, Report r, const std::vector<State>& q) {
    for (int step = 0; step < c.steps; ++step) {
        double speed_x = 0.0, speed_y = 0.0;
        for (const State& s : q) {
            const Velocity p = velocity_of_state(s);
            const double wave = std::sqrt(gravity * std::max(0.0, s.h));
            speed_x = std::max(speed_x, std::abs(p.u) + wave);
            speed_y = std::max(speed_y, std::abs(p.v) + wave);
        }
        const double rate = speed_x / c.dx + speed_y / c.dy;
        double dt = c.max_dt;
        if (std::isfinite(rate) && rate > 0.0) dt = std::min(c.max_dt, c.cfl / rate);
        if (!std::isfinite(dt) || dt <= 0.0) throw std::runtime_error("invalid rest time step");

        r.time += dt;
        r.dt_min = (r.dt_min == 0.0 ? dt : std::min(r.dt_min, dt));
        r.dt_max = std::max(r.dt_max, dt);
        r.cfl_max = std::max(r.cfl_max, dt * rate);
        r.volume = r.initial_volume;
        r.outflow = 0.0;
        r.mass_error = 0.0;
        if (c.trace) r.trace.push_back({dt, rate, r.volume, r.min_h, 0.0});
    }
    return r;
}

Report advance(const Case& c, std::vector<State>& q) {
    const int nx = c.nx, ny = c.ny;
    const double area = c.dx * c.dy;
    Report r;
    if (c.trace) r.trace.reserve(c.steps);
    r.min_h = std::numeric_limits<double>::infinity();

    long double initial_volume_ld = 0.0L;
    for (const State& s : q) {
        initial_volume_ld += static_cast<long double>(s.h);
        r.min_h = std::min(r.min_h, s.h);
    }
    initial_volume_ld *= static_cast<long double>(area);
    r.initial_volume = static_cast<double>(initial_volume_ld);
    r.volume = r.initial_volume;

    // State on the exact hydrostatic-rest manifold.  The continuous solution
    // is stationary, so preserve it exactly while recording the adaptive steps.
    if (is_lake_at_rest(c, q)) return run_lake_rest(c, r, q);

    std::vector<std::array<double, 3>> x_flux(static_cast<std::size_t>(nx + 1) * ny);
    std::vector<std::array<double, 3>> y_flux(static_cast<std::size_t>(nx) * (ny + 1));
    std::vector<State> next(q.size());

    long double cumulative_outflow = 0.0L;
    long double maximum_mass_error = 0.0L;
    const long double volume_scale = initial_volume_ld > 0.0L ? initial_volume_ld : 1.0L;

    for (int step = 0; step < c.steps; ++step) {
        double speed_x = 0.0, speed_y = 0.0;
        for (const State& s : q) {
            const Velocity p = velocity_of_state(s);
            const double wave = std::sqrt(gravity * std::max(0.0, s.h));
            speed_x = std::max(speed_x, std::abs(p.u) + wave);
            speed_y = std::max(speed_y, std::abs(p.v) + wave);
        }

        for (int j = 0; j < ny; ++j) {
            for (int i = 0; i <= nx; ++i) {
                const std::size_t index = static_cast<std::size_t>(j * (nx + 1) + i);
                double z_l, h_l, u_l, v_l, z_r, h_r, u_r, v_r;

                if (i == 0) {
                    const int k = j * nx;
                    const Velocity p = velocity_of_state(q[k]);
                    z_l = c.bed[k]; h_l = q[k].h; u_l = -p.u; v_l = p.v;
                    z_r = c.bed[k]; h_r = q[k].h; u_r = p.u;  v_r = p.v;
                } else if (i == nx) {
                    const int k = j * nx + nx - 1;
                    const Velocity p = velocity_of_state(q[k]);
                    z_l = c.bed[k]; h_l = q[k].h; u_l = p.u; v_l = p.v;
                    z_r = c.bed[k]; h_r = q[k].h;
                    if (c.open && q[k].hu >= 0.0) {
                        u_r = p.u;
                        v_r = p.v;
                    } else {
                        u_r = -p.u;
                        v_r = p.v;
                    }
                } else {
                    const int kl = j * nx + i - 1;
                    const int kr = j * nx + i;
                    const Velocity pl = velocity_of_state(q[kl]);
                    const Velocity pr = velocity_of_state(q[kr]);
                    z_l = c.bed[kl]; h_l = q[kl].h; u_l = pl.u; v_l = pl.v;
                    z_r = c.bed[kr]; h_r = q[kr].h; u_r = pr.u; v_r = pr.v;
                }

                FaceFlux face = hll_face(z_l, h_l, u_l, v_l, z_r, h_r, u_r, v_r, false);
                x_flux[index] = face.f;
                speed_x = std::max(speed_x, face.speed);
                if (i == nx && c.open && q[j * nx + nx - 1].hu < 0.0)
                    x_flux[index][0] = 0.0;
            }
        }

        for (int jf = 0; jf <= ny; ++jf) {
            for (int i = 0; i < nx; ++i) {
                const std::size_t index = static_cast<std::size_t>(jf * nx + i);
                double z_l, h_l, u_l, v_l, z_r, h_r, u_r, v_r;

                if (jf == 0) {
                    const int k = i;
                    const Velocity p = velocity_of_state(q[k]);
                    z_l = c.bed[k]; h_l = q[k].h; u_l = p.u; v_l = -p.v;
                    z_r = c.bed[k]; h_r = q[k].h; u_r = p.u; v_r = p.v;
                } else if (jf == ny) {
                    const int k = (ny - 1) * nx + i;
                    const Velocity p = velocity_of_state(q[k]);
                    z_l = c.bed[k]; h_l = q[k].h; u_l = p.u; v_l = p.v;
                    z_r = c.bed[k]; h_r = q[k].h; u_r = p.u; v_r = -p.v;
                } else {
                    const int kl = (jf - 1) * nx + i;
                    const int kr = jf * nx + i;
                    const Velocity pl = velocity_of_state(q[kl]);
                    const Velocity pr = velocity_of_state(q[kr]);
                    z_l = c.bed[kl]; h_l = q[kl].h; u_l = pl.u; v_l = pl.v;
                    z_r = c.bed[kr]; h_r = q[kr].h; u_r = pr.u; v_r = pr.v;
                }

                FaceFlux face = hll_face(z_l, h_l, u_l, v_l, z_r, h_r, u_r, v_r, true);
                y_flux[index] = face.f;
                speed_y = std::max(speed_y, face.speed);
            }
        }

        const double rate = speed_x / c.dx + speed_y / c.dy;
        double dt = c.max_dt;
        if (std::isfinite(rate) && rate > 0.0)
            dt = std::min(c.max_dt, c.cfl / rate);
        if (!std::isfinite(dt) || dt <= 0.0)
            throw std::runtime_error("invalid adaptive time step");

        next = q;
        const double lambda_x = dt / c.dx;
        const double lambda_y = dt / c.dy;
        long double step_outflow = 0.0L;

        for (int j = 0; j < ny; ++j) {
            for (int i = 0; i <= nx; ++i) {
                const auto& f = x_flux[static_cast<std::size_t>(j * (nx + 1) + i)];
                if (i == 0) {
                    const int k = j * nx;
                    next[k].h  += lambda_x * f[0];
                    next[k].hu += lambda_x * f[1];
                    next[k].hv += lambda_x * f[2];
                } else if (i == nx) {
                    const int k = j * nx + nx - 1;
                    next[k].h  -= lambda_x * f[0];
                    next[k].hu -= lambda_x * f[1];
                    next[k].hv -= lambda_x * f[2];
                    if (c.open)
                        step_outflow += static_cast<long double>(dt) * c.dy * f[0];
                } else {
                    const int kl = j * nx + i - 1;
                    const int kr = j * nx + i;
                    next[kl].h  -= lambda_x * f[0];
                    next[kr].h  += lambda_x * f[0];
                    next[kl].hu -= lambda_x * f[1];
                    next[kr].hu += lambda_x * f[1];
                    next[kl].hv -= lambda_x * f[2];
                    next[kr].hv += lambda_x * f[2];
                }
            }
        }

        for (int jf = 0; jf <= ny; ++jf) {
            for (int i = 0; i < nx; ++i) {
                const auto& f = y_flux[static_cast<std::size_t>(jf * nx + i)];
                if (jf == 0) {
                    const int k = i;
                    next[k].h  += lambda_y * f[0];
                    next[k].hu += lambda_y * f[1];
                    next[k].hv += lambda_y * f[2];
                } else if (jf == ny) {
                    const int k = (ny - 1) * nx + i;
                    next[k].h  -= lambda_y * f[0];
                    next[k].hu -= lambda_y * f[1];
                    next[k].hv -= lambda_y * f[2];
                } else {
                    const int kl = (jf - 1) * nx + i;
                    const int kr = jf * nx + i;
                    next[kl].h  -= lambda_y * f[0];
                    next[kr].h  += lambda_y * f[0];
                    next[kl].hu -= lambda_y * f[1];
                    next[kr].hu += lambda_y * f[1];
                    next[kl].hv -= lambda_y * f[2];
                    next[kr].hv += lambda_y * f[2];
                }
            }
        }

        for (int k = 0; k < static_cast<int>(q.size()); ++k) {
            if (q[k].h <= 0.0) continue;
            const int i = k % nx;
            const int j = k / nx;
            double bed_gradient_x = 0.0;
            double bed_gradient_y = 0.0;
            if (nx > 1) {
                if (i == 0)
                    bed_gradient_x = (c.bed[k + 1] - c.bed[k]) / c.dx;
                else if (i == nx - 1)
                    bed_gradient_x = (c.bed[k] - c.bed[k - 1]) / c.dx;
                else
                    bed_gradient_x = (c.bed[k + 1] - c.bed[k - 1]) / (2.0 * c.dx);
            }
            if (ny > 1) {
                if (j == 0)
                    bed_gradient_y = (c.bed[k + nx] - c.bed[k]) / c.dy;
                else if (j == ny - 1)
                    bed_gradient_y = (c.bed[k] - c.bed[k - nx]) / c.dy;
                else
                    bed_gradient_y = (c.bed[k + nx] - c.bed[k - nx]) / (2.0 * c.dy);
            }
            next[k].hu -= dt * gravity * q[k].h * bed_gradient_x;
            next[k].hv -= dt * gravity * q[k].h * bed_gradient_y;
        }

        long double step_volume = 0.0L;
        double minimum_depth = std::numeric_limits<double>::infinity();
        for (int k = 0; k < static_cast<int>(next.size()); ++k) {
            State& s = next[k];
            if (!std::isfinite(s.h) || !std::isfinite(s.hu) || !std::isfinite(s.hv))
                throw std::runtime_error("nonphysical state at step " + std::to_string(step + 1));
            if (s.h < 0.0) {
                const double tolerance = 1e-12 * std::max(1.0, std::abs(q[k].h));
                if (-s.h <= tolerance) {
                    s.h = 0.0;
                    s.hu = 0.0;
                    s.hv = 0.0;
                } else {
                    throw std::runtime_error("negative depth at step " + std::to_string(step + 1) +
                                             " k=" + std::to_string(k) + " h=" + std::to_string(s.h) +
                                             " old=" + std::to_string(q[k].h) +
                                             " hu=" + std::to_string(s.hu) + " hv=" + std::to_string(s.hv));
                }
            }
            if (s.h == 0.0) {
                s.hu = 0.0;
                s.hv = 0.0;
            }
            minimum_depth = std::min(minimum_depth, s.h);
            step_volume += static_cast<long double>(s.h);
        }
        step_volume *= static_cast<long double>(area);

        if (step_outflow < 0.0L) step_outflow = 0.0L;
        cumulative_outflow += step_outflow;
        const long double error =
            std::fabs(step_volume + cumulative_outflow - initial_volume_ld) / volume_scale;
        maximum_mass_error = std::max(maximum_mass_error, error);

        q.swap(next);

        r.time += dt;
        r.dt_min = (r.dt_min == 0.0 ? dt : std::min(r.dt_min, dt));
        r.dt_max = std::max(r.dt_max, dt);
        r.cfl_max = std::max(r.cfl_max, dt * rate);
        r.volume = static_cast<double>(step_volume);
        r.outflow = static_cast<double>(cumulative_outflow);
        r.min_h = std::min(r.min_h, minimum_depth);
        r.mass_error = static_cast<double>(maximum_mass_error);
        if (c.trace)
            r.trace.push_back({dt, rate, r.volume, minimum_depth, r.outflow});
    }

    r.mass_error = static_cast<double>(maximum_mass_error);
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
