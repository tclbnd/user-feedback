#include "model.hpp"

#include <iomanip>
#include <iostream>
#include <limits>
#include <new>

namespace {
int integer(const std::string& text) {
    std::size_t end = 0;
    const auto value = std::stoll(text, &end);
    if (end != text.size() || value < 0 || value > std::numeric_limits<int>::max())
        throw std::invalid_argument("integer");
    return static_cast<int>(value);
}

double number(const std::string& text) {
    std::size_t end = 0;
    const double value = std::stod(text, &end);
    if (end != text.size() || !std::isfinite(value))
        throw std::invalid_argument("number");
    return value;
}

void nullable(bool available, double value) {
    if (available)
        std::cout << value;
    else
        std::cout << "null";
}
}

Options parse(int argc, char** argv) {
    if (argc < 2)
        throw std::invalid_argument("mode");
    const std::string mode = argv[1];
    if ((mode != "run" && mode != "bench") || argc % 2 != 0)
        throw std::invalid_argument("mode");
    Options o;
    for (int i = 2; i < argc; i += 2) {
        const std::string key = argv[i], value = argv[i+1];
        if (key == "--n" && o.n == 0) {
            o.n = integer(value);
            if (o.n == 0)
                throw std::invalid_argument("grid");
        } else if (key == "--steps" && o.steps < 0) {
            o.steps = integer(value);
        } else if (mode == "run" && key == "--case" && o.name.empty() && !value.empty()) {
            o.name = value;
        } else if (mode == "run" && key == "--nu" && o.nu < 0) {
            o.nu = number(value);
            if (o.nu < 0)
                throw std::invalid_argument("viscosity");
        } else if (mode == "run" && key == "--dt" && o.dt == 0) {
            o.dt = number(value);
            if (o.dt <= 0)
                throw std::invalid_argument("timestep");
        } else {
            throw std::invalid_argument("option");
        }
    }
    if (mode == "bench") {
        o.name = "double_shear";
        o.nu = 0.001;
        o.dt = 0.01;
    }
    if (o.n < 8 || o.n > 512 || (o.n & (o.n-1)) || o.steps < 0 || o.steps > 2000
        || o.dt <= 0 || o.nu < 0 || !std::isfinite(o.dt*o.steps)
        || (o.name != "taylor_green" && o.name != "double_shear" && o.name != "dipole"))
        throw std::invalid_argument("parameters");
    return o;
}

void report(const Options& o, const Metrics& a, const Metrics& b, double seconds) {
    std::cout << std::setprecision(16)
              << "{\"case\":\"" << o.name << "\",\"n\":" << o.n << ",\"steps\":" << o.steps
              << ",\"l2_err\":";
    nullable(o.name == "taylor_green", b.l2);
    std::cout << ",\"linf_err\":";
    nullable(o.name == "taylor_green", b.linf);
    std::cout << ",\"circulation_drift\":" << std::abs(b.circulation-a.circulation)
              << ",\"energy_start\":" << a.energy << ",\"energy_end\":" << b.energy
              << ",\"enstrophy_start\":" << a.enstrophy << ",\"enstrophy_end\":" << b.enstrophy
              << ",\"symmetry_err\":";
    nullable(o.name != "double_shear", b.symmetry);
    std::cout << ",\"divergence_err\":" << b.divergence
              << ",\"rms_change\":" << b.rms_change << ",\"seconds\":" << seconds << "}\n";
}

int main(int argc, char** argv) {
    try {
        simulate(parse(argc, argv));
        return 0;
    } catch (const std::invalid_argument&) {
        std::cout << "{\"error\":\"ERR_ARGS\"}\n";
    } catch (const std::out_of_range&) {
        std::cout << "{\"error\":\"ERR_ARGS\"}\n";
    } catch (const std::bad_alloc&) {
        std::cout << "{\"error\":\"ERR_MEMORY\"}\n";
    } catch (const std::runtime_error& e) {
        std::cout << "{\"error\":\"" << e.what() << "\"}\n";
    }
    return 2;
}
