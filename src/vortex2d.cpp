#include "model.hpp"
#include "grid.hpp"

#include <chrono>
#include <vector>

namespace {
constexpr int grid_cap = 64;

struct Frame {
    Grid omega;
    Grid psi;
    Grid u;
    Grid v;

    explicit Frame(int n) :
        omega(n, std::vector<double>(n)),
        psi(omega),
        u(omega),
        v(omega) {}

    void initialize(const Options& o);
};

void Frame::initialize(const Options& o) {
    const double h = 2*pi/o.n;
    for (int y = 0; y < o.n; ++y) {
        for (int x = 0; x < o.n; ++x) {
            omega[y][x] = initial(o.name, x*h, y*h);
        }
    }
}

class Flow {
public:
    Flow(int n, double nu) :
        n_(n),
        h_(2*pi/n),
        nu_(nu),
        cells_(n) {}

    void balance(Frame& frame) const {
        update_stream(frame);
        update_velocity(frame);
    }

    Frame advance(const Frame& frame, double dt) const;

private:
    void update_stream(Frame& frame) const;
    void update_velocity(Frame& frame) const;
    void transport(const Frame& current, Frame& next, double dt) const;

    int n_;
    double h_;
    double nu_;
    Neighborhood cells_;
};

void Flow::update_stream(Frame& frame) const {
    Grid next(n_, std::vector<double>(n_));
    for (int pass = 0; pass < 30; ++pass) {
        for (int y = 0; y < n_; ++y) {
            for (int x = 0; x < n_; ++x) {
                const auto around = cells_.axial(frame.psi, x, y);
                next[y][x] = 0.25*(around[0] + around[1] + around[2] + around[3]
                                  + h_*h_*frame.omega[y][x]);
            }
        }
        next.swap(frame.psi);
    }
}

void Flow::update_velocity(Frame& frame) const {
    for (int y = 0; y < n_; ++y) {
        for (int x = 0; x < n_; ++x) {
            const auto around = cells_.axial(frame.psi, x, y);
            frame.u[y][x] = -(around[2]-around[3])/(2*h_);
            frame.v[y][x] = (around[0]-frame.psi[y][x])/h_;
        }
    }
}

void Flow::transport(const Frame& current, Frame& next, double dt) const {
    for (int y = 0; y < n_; ++y) {
        for (int x = 0; x < n_; ++x) {
            const auto around = cells_.axial(current.omega, x, y);
            const double w = current.omega[y][x];
            const double u = current.u[y][x];
            const double v = current.v[y][x];
            const double dx = (u >= 0 ? w-around[1] : around[0]-w)/h_;
            const double dy = (v >= 0 ? w-around[3] : around[2]-w)/h_;
            const double lap = (around[0]+around[1]+around[2]+around[3]-4*w)/(h_*h_);
            const double updated = w+dt*(nu_*lap-u*dx-v*dy);
            if (!std::isfinite(updated)) {
                throw std::runtime_error("ERR_NUMERIC");
            }
            next.omega[y][x] = updated;
        }
    }
}

Frame Flow::advance(const Frame& frame, double dt) const {
    Frame next(n_);
    next.psi = frame.psi;
    transport(frame, next, dt);
    balance(next);
    return next;
}

Metrics sample_frame(const Options& o, const Frame& frame) {
    return measure(o, [&](int x, int y, bool stream) {
        return stream ? frame.psi[y][x] : frame.omega[y][x];
    }, true);
}
}

void simulate(const Options& o) {
    if (o.n > grid_cap) {
        throw std::runtime_error("ERR_GRID_CAP");
    }
    const auto begin = std::chrono::steady_clock::now();
    const Flow flow(o.n, o.nu);
    std::vector<Frame> history;
    history.reserve(o.steps+1);
    history.emplace_back(o.n);
    Frame& first = history.front();
    first.initialize(o);
    flow.balance(first);

    Options initial_options = o;
    initial_options.steps = 0;
    const Metrics start = sample_frame(initial_options, first);
    for (int step = 0; step < o.steps; ++step) {
        history.push_back(flow.advance(history.back(), o.dt));
    }
    const Metrics end = sample_frame(o, history.back());
    const auto elapsed = std::chrono::steady_clock::now()-begin;
    report(o, start, end, std::chrono::duration<double>(elapsed).count());
}
