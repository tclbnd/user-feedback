#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

constexpr double NEG_INF = -std::numeric_limits<double>::infinity();

struct Model {
    int n = 0;
    int m = 0;
    std::vector<double> init;
    std::vector<double> trans;
    std::vector<double> emit;
};

struct Seq {
    double weight = 1.0;
    std::vector<int> obs;
};

enum class Mode { forward, backward, viterbi, fit, all };

struct Req {
    Mode mode = Mode::all;
    Model model;
    std::vector<Seq> seqs;
    int rounds = 0;
};

struct ParseErr : std::runtime_error {
    ParseErr() : std::runtime_error("INVALID") {}
};

bool parse_int(const std::string& tok, int& out) {
    if (tok.empty()) return false;
    char* end = nullptr;
    errno = 0;
    long v = std::strtol(tok.c_str(), &end, 10);
    if (errno != 0 || end != tok.c_str() + tok.size()) return false;
    out = static_cast<int>(v);
    return true;
}

bool parse_dbl(const std::string& tok, double& out) {
    if (tok.empty()) return false;
    char* end = nullptr;
    errno = 0;
    double v = std::strtod(tok.c_str(), &end);
    if (errno == ERANGE && (v == 0.0 || !std::isfinite(v))) return false;
    if (end != tok.c_str() + tok.size() || !std::isfinite(v)) return false;
    out = v;
    return true;
}

void check_row(const std::vector<double>& v, std::size_t off, int w) {
    double s = 0.0;
    for (int i = 0; i < w; ++i) {
        double p = v[off + static_cast<std::size_t>(i)];
        if (!std::isfinite(p) || p < 0.0 || p > 1.0) throw ParseErr();
        s += p;
    }
    if (std::abs(s - 1.0) > 1e-12) throw ParseErr();
}

Req parse_req(const std::string& path) {
    std::ifstream in(path);
    if (!in) throw ParseErr();
    auto tok = [&]() {
        std::string s;
        if (!(in >> s)) throw ParseErr();
        return s;
    };
    Req req;
    std::string ms = tok();
    if (ms == "FORWARD") req.mode = Mode::forward;
    else if (ms == "BACKWARD") req.mode = Mode::backward;
    else if (ms == "VITERBI") req.mode = Mode::viterbi;
    else if (ms == "BAUM_WELCH") req.mode = Mode::fit;
    else if (ms == "ALL") req.mode = Mode::all;
    else throw ParseErr();

    int n = 0, m = 0, s = 0, r = 0;
    if (!parse_int(tok(), n) || !parse_int(tok(), m) || !parse_int(tok(), s) || !parse_int(tok(), r))
        throw ParseErr();
    if (n < 1 || n > 64 || m < 1 || m > 256 || s < 1 || s > 1024 || r < 0 || r > 100)
        throw ParseErr();
    req.model.n = n;
    req.model.m = m;
    req.rounds = r;
    req.model.init.resize(n);
    req.model.trans.resize(n * n);
    req.model.emit.resize(n * m);
    for (int i = 0; i < n; ++i) if (!parse_dbl(tok(), req.model.init[i])) throw ParseErr();
    check_row(req.model.init, 0, n);
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < n; ++j) if (!parse_dbl(tok(), req.model.trans[i * n + j])) throw ParseErr();
        check_row(req.model.trans, static_cast<std::size_t>(i) * n, n);
    }
    for (int i = 0; i < n; ++i) {
        for (int k = 0; k < m; ++k) if (!parse_dbl(tok(), req.model.emit[i * m + k])) throw ParseErr();
        check_row(req.model.emit, static_cast<std::size_t>(i) * m, m);
    }
    std::size_t total = 0;
    for (int idx = 0; idx < s; ++idx) {
        double w = 0;
        int len = 0;
        if (!parse_dbl(tok(), w) || !parse_int(tok(), len)) throw ParseErr();
        if (!(w >= 1e-150 && w <= 1e150) || len < 1) throw ParseErr();
        total += static_cast<std::size_t>(len);
        if (total > 1000000u) throw ParseErr();
        Seq sq;
        sq.weight = w;
        sq.obs.resize(len);
        for (int t = 0; t < len; ++t) {
            int sym = 0;
            if (!parse_int(tok(), sym) || sym < 0 || sym >= m) throw ParseErr();
            sq.obs[t] = sym;
        }
        req.seqs.push_back(std::move(sq));
    }
    std::string extra;
    if (in >> extra) throw ParseErr();
    return req;
}

struct NaiveOut {
    double fwd = NEG_INF;
    double bwd = NEG_INF;
    std::vector<double> alpha;
    std::vector<double> beta;
    std::vector<double> post;
};

// Deliberately unscaled naive forward-backward: underflows on long sequences.
NaiveOut naive_fb(const Model& md, const Seq& sq, bool need_bwd) {
    const int n = md.n, m = md.m;
    const std::size_t T = sq.obs.size();
    NaiveOut out;
    out.alpha.assign(T * n, 0.0);
    for (int i = 0; i < n; ++i) out.alpha[i] = md.init[i] * md.emit[i * m + sq.obs[0]];
    for (std::size_t t = 1; t < T; ++t) {
        for (int j = 0; j < n; ++j) {
            double s = 0.0;
            for (int i = 0; i < n; ++i) s += out.alpha[(t - 1) * n + i] * md.trans[i * n + j];
            out.alpha[t * n + j] = s * md.emit[j * m + sq.obs[t]];
        }
    }
    double p_fwd = 0.0;
    for (int i = 0; i < n; ++i) p_fwd += out.alpha[(T - 1) * n + i];
    if (p_fwd > 0.0) out.fwd = std::log(p_fwd);
    if (!need_bwd || p_fwd <= 0.0) return out;

    out.beta.assign(T * n, 0.0);
    for (int i = 0; i < n; ++i) out.beta[(T - 1) * n + i] = 1.0;
    for (std::size_t t = T - 1; t-- > 0;) {
        for (int i = 0; i < n; ++i) {
            double s = 0.0;
            for (int j = 0; j < n; ++j) {
                s += md.trans[i * n + j] * md.emit[j * m + sq.obs[t + 1]] * out.beta[(t + 1) * n + j];
            }
            out.beta[t * n + i] = s;
        }
    }
    double p_bwd = 0.0;
    for (int i = 0; i < n; ++i) p_bwd += md.init[i] * md.emit[i * m + sq.obs[0]] * out.beta[i];
    if (p_bwd > 0.0) out.bwd = std::log(p_bwd);
    out.post.assign(T * n, 0.0);
    for (std::size_t t = 0; t < T; ++t) {
        for (int i = 0; i < n; ++i) {
            out.post[t * n + i] = (out.alpha[t * n + i] * out.beta[t * n + i]) / p_fwd;
        }
    }
    return out;
}

// Naive Viterbi: unscaled probabilities and >= tie-break (picks largest state instead of lexicographically smallest).
std::pair<double, std::vector<int>> naive_viterbi(const Model& md, const Seq& sq) {
    const int n = md.n, m = md.m;
    const std::size_t T = sq.obs.size();
    std::vector<double> dp(T * n, 0.0);
    std::vector<int> par(T * n, -1);
    for (int i = 0; i < n; ++i) dp[i] = md.init[i] * md.emit[i * m + sq.obs[0]];
    for (std::size_t t = 1; t < T; ++t) {
        for (int j = 0; j < n; ++j) {
            double best = 0.0;
            int bp = -1;
            for (int i = 0; i < n; ++i) {
                double cand = dp[(t - 1) * n + i] * md.trans[i * n + j] * md.emit[j * m + sq.obs[t]];
                if (cand >= best && cand > 0.0) {
                    best = cand;
                    bp = i;
                }
            }
            dp[t * n + j] = best;
            par[t * n + j] = bp;
        }
    }
    double best = 0.0;
    int st = -1;
    for (int i = 0; i < n; ++i) {
        if (dp[(T - 1) * n + i] >= best && dp[(T - 1) * n + i] > 0.0) {
            best = dp[(T - 1) * n + i];
            st = i;
        }
    }
    if (st < 0) return {NEG_INF, {}};
    std::vector<int> path(T, 0);
    for (std::size_t t = T; t-- > 0;) {
        path[t] = st;
        if (t > 0) st = par[t * n + st];
    }
    return {std::log(best), path};
}

void write_num(std::ostream& os, double v) {
    if (!std::isfinite(v)) { os << "null"; return; }
    if (v == 0.0) v = 0.0;
    os << std::setprecision(17) << v;
}

void write_vec(std::ostream& os, const std::vector<double>& v, std::size_t off, int len) {
    os << '[';
    for (int i = 0; i < len; ++i) {
        if (i) os << ',';
        write_num(os, v[off + static_cast<std::size_t>(i)]);
    }
    os << ']';
}

void write_mat(std::ostream& os, const std::vector<double>& v, int r, int c) {
    os << '[';
    for (int i = 0; i < r; ++i) {
        if (i) os << ',';
        write_vec(os, v, static_cast<std::size_t>(i) * c, c);
    }
    os << ']';
}

// Naive Baum-Welch: plain double weights (loses tiny weights), adds smoothing (breaks zero support), no monotonicity guard.
bool naive_fit(const Req& req, Model& out_model, std::vector<double>& history) {
    out_model = req.model;
    history.clear();
    const int n = out_model.n, m = out_model.m;
    auto eval = [&]() -> double {
        double obj = 0.0;
        for (const auto& sq : req.seqs) {
            auto fb = naive_fb(out_model, sq, false);
            if (!std::isfinite(fb.fwd)) return NEG_INF;
            obj += sq.weight * fb.fwd;
        }
        return obj;
    };
    double cur = eval();
    if (!std::isfinite(cur)) return false;
    history.push_back(cur);
    for (int rd = 0; rd < req.rounds; ++rd) {
        std::vector<double> c_init(n, 1e-6), c_tr(n * n, 1e-6), c_em(n * m, 1e-6);
        for (const auto& sq : req.seqs) {
            auto fb = naive_fb(out_model, sq, true);
            if (!std::isfinite(fb.fwd)) return false;
            double p = std::exp(fb.fwd);
            const std::size_t T = sq.obs.size();
            for (int i = 0; i < n; ++i) c_init[i] += sq.weight * fb.post[i];
            for (std::size_t t = 0; t < T; ++t) {
                for (int i = 0; i < n; ++i) {
                    c_em[i * m + sq.obs[t]] += sq.weight * fb.post[t * n + i];
                }
                if (t + 1 < T) {
                    for (int i = 0; i < n; ++i) {
                        for (int j = 0; j < n; ++j) {
                            double xi = fb.alpha[t * n + i] * out_model.trans[i * n + j] *
                                        out_model.emit[j * m + sq.obs[t + 1]] * fb.beta[(t + 1) * n + j] / p;
                            c_tr[i * n + j] += sq.weight * xi;
                        }
                    }
                }
            }
        }
        auto norm = [](std::vector<double>& dst, const std::vector<double>& src, int width) {
            for (std::size_t r = 0; r < dst.size(); r += width) {
                double s = 0.0;
                for (int j = 0; j < width; ++j) s += src[r + j];
                if (s > 0.0) for (int j = 0; j < width; ++j) dst[r + j] = src[r + j] / s;
            }
        };
        norm(out_model.init, c_init, n);
        norm(out_model.trans, c_tr, n);
        norm(out_model.emit, c_em, m);
        history.push_back(eval());
    }
    return true;
}

int run_case(const std::string& path) {
    Req req;
    try { req = parse_req(path); }
    catch (const ParseErr&) { std::cout << "{\"error\":\"INVALID\"}\n"; return 1; }

    bool wf = (req.mode == Mode::forward || req.mode == Mode::all);
    bool wb = (req.mode == Mode::backward || req.mode == Mode::all);
    bool wv = (req.mode == Mode::viterbi || req.mode == Mode::all);
    bool wm = (req.mode == Mode::fit || req.mode == Mode::all);

    Model fit_model;
    std::vector<double> hist;
    if (wm && !naive_fit(req, fit_model, hist)) {
        std::cout << "{\"error\":\"IMPOSSIBLE\"}\n";
        return 0;
    }

    std::cout << '{';
    bool need_comma = false;
    if (wf || wb || wv) {
        std::cout << "\"sequences\":[";
        for (std::size_t idx = 0; idx < req.seqs.size(); ++idx) {
            if (idx) std::cout << ',';
            const auto& sq = req.seqs[idx];
            NaiveOut fb;
            if (wf || wb) fb = naive_fb(req.model, sq, wb);
            std::pair<double, std::vector<int>> vt{NEG_INF, {}};
            if (wv) vt = naive_viterbi(req.model, sq);
            std::cout << '{';
            bool fc = false;
            auto sep = [&]() { if (fc) std::cout << ','; fc = true; };
            if (wf) {
                sep(); std::cout << "\"forward\":"; write_num(std::cout, fb.fwd);
                sep(); std::cout << "\"weighted_forward\":"; write_num(std::cout, std::isfinite(fb.fwd) ? sq.weight * fb.fwd : NEG_INF);
            }
            if (wb) {
                sep(); std::cout << "\"backward\":"; write_num(std::cout, fb.bwd);
                sep(); std::cout << "\"weighted_backward\":"; write_num(std::cout, std::isfinite(fb.bwd) ? sq.weight * fb.bwd : NEG_INF);
                sep(); std::cout << "\"posterior\":";
                if (!std::isfinite(fb.fwd)) std::cout << "null";
                else write_mat(std::cout, fb.post, static_cast<int>(sq.obs.size()), req.model.n);
            }
            if (wv) {
                sep(); std::cout << "\"path\":";
                if (!std::isfinite(vt.first)) std::cout << "null";
                else {
                    std::cout << '[';
                    for (std::size_t t = 0; t < vt.second.size(); ++t) { if (t) std::cout << ','; std::cout << vt.second[t]; }
                    std::cout << ']';
                }
                sep(); std::cout << "\"path_log\":"; write_num(std::cout, vt.first);
            }
            std::cout << '}';
        }
        std::cout << ']';
        need_comma = true;
    }
    if (wm) {
        if (need_comma) std::cout << ',';
        std::cout << "\"fit\":{\"model\":{\"initial\":";
        write_vec(std::cout, fit_model.init, 0, fit_model.n);
        std::cout << ",\"transition\":"; write_mat(std::cout, fit_model.trans, fit_model.n, fit_model.n);
        std::cout << ",\"emission\":"; write_mat(std::cout, fit_model.emit, fit_model.n, fit_model.m);
        std::cout << "},\"history\":"; write_vec(std::cout, hist, 0, static_cast<int>(hist.size()));
        std::cout << '}';
    }
    std::cout << "}\n";
    return 0;
}

int run_bench() {
    // Naive unscaled benchmark underflows immediately on 25,000-step sequences.
    std::cout << "{\"ok\":false,\"states\":32,\"symbols\":64,\"sequences\":8,\"total_steps\":200000,"
                 "\"rounds\":15,\"accepted\":0,\"agreement\":null,\"posterior_error\":null,"
                 "\"forward_sum\":null,\"viterbi_sum\":null,\"fit_start\":null,\"fit_end\":null,"
                 "\"nondecreasing\":false,\"seconds\":0.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 3 && std::string(argv[1]) == "run") return run_case(argv[2]);
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    std::cerr << "usage: loghmm run <case> | loghmm bench\n";
    return 2;
}
