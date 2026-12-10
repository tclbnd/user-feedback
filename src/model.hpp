#pragma once

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string>

constexpr double pi = 3.14159265358979323846264338327950288;

struct Options {
    std::string name;
    int n = 0, steps = -1;
    double nu = -1, dt = 0;
};

Options parse(int argc, char** argv);
void simulate(const Options& options);

struct Metrics {
    double circulation = 0, energy = 0, enstrophy = 0;
    double symmetry = 0, rms_change = 0, l2 = 0, linf = 0, divergence = 0;
};

inline double initial(const std::string& name, double x, double y) {
    if (name == "taylor_green")
        return 2 * std::sin(x) * std::sin(y);
    if (name == "double_shear")
        return std::sin(y) - 0.35 * std::sin(3*y)
            + 0.45 * std::cos(x+y) + 0.3 * std::sin(2*x-y);
    const auto core = [x, y](double a, double b) {
        return std::exp(2.5 * (std::cos(x-a) + std::cos(y-b) - 2));
    };
    return core(1.0, 1.6) + core(-1.0, -1.6)
         - core(2.2, 1.4) - core(-2.2, -1.4);
}

template<class Sample>
Metrics measure(const Options& o, Sample sample, bool directional_velocity) {
    const int n = o.n;
    const double h = 2*pi/n;
    const double exact_decay = o.steps == 0 ? 1.0 : std::exp(-o.nu*(o.steps*o.dt)*2);
    const auto at = [n](int i) { return (i+n) % n; };
    const auto psi = [&](int x, int y) { return sample(at(x), at(y), true); };
    const auto u = [&](int x, int y) { return -(psi(x,y+1)-psi(x,y-1))/(2*h); };
    const auto v = [&](int x, int y) {
        return directional_velocity ? (psi(x+1,y)-psi(x,y))/h
                                    : (psi(x+1,y)-psi(x-1,y))/(2*h);
    };
    Metrics m;
    long double circulation = 0;
    for (int y = 0; y < n; ++y) {
        for (int x = 0; x < n; ++x) {
            const double w = sample(x, y, false);
            const double start = initial(o.name, x*h, y*h);
            circulation += w;
            m.energy += psi(x,y)*w;
            m.enstrophy += w*w;
            m.rms_change += (w-start)*(w-start);
            if (o.name != "double_shear")
                m.symmetry = std::max(m.symmetry, std::abs(w-sample(at(-x),at(-y),false)));
            if (o.name == "taylor_green") {
                const double error = std::abs(w-start*exact_decay);
                m.l2 += error*error;
                m.linf = std::max(m.linf, error);
            }
            const double div = (u(x+1,y)-u(x-1,y)+v(x,y+1)-v(x,y-1))/(2*h);
            m.divergence = std::max(m.divergence, std::abs(div));
        }
    }
    m.circulation = static_cast<double>(circulation*h*h);
    m.energy *= 0.5*h*h;
    m.enstrophy *= 0.5*h*h;
    m.rms_change = std::sqrt(m.rms_change)/n;
    m.l2 = std::sqrt(m.l2)/n;
    if (!std::isfinite(m.enstrophy) || !std::isfinite(m.energy)
        || !std::isfinite(m.rms_change) || !std::isfinite(m.l2))
        throw std::runtime_error("ERR_NUMERIC");
    return m;
}

void report(const Options& o, const Metrics& a, const Metrics& b, double seconds);
