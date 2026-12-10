#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

struct Sample { double x; double w; };
struct Centroid { double mean; double w; };

// Bounded merging t-digest with normalised (weight-scale invariant) masses.
//
// Consecutive observations are collected in a small buffer and compacted
// into a centroid list.  Every stored mass is expressed in units of
// `wscale_`, the weight of the most recently *re-normalised* observation.
// Only weight ratios matter for the summary, so multiplying every input
// weight by the same positive constant leaves all stored ratios, the
// centroid structure and every query result unchanged.
class TDigest {
public:
    void init(double delta) {
        delta_ = (std::isfinite(delta) && delta >= 20.0) ? delta : 100.0;
        // The blending scale below spans a fixed k-range of `scale_`; with
        // the greedy invariant Delta k <= 1 this yields at most ~delta + 2
        // clusters, inside the contract bound ceil(delta) + 4.
        scale_ = delta_;
        buffer_limit_ = static_cast<size_t>(std::max(64.0, 8.0 * delta_));
        max_centroids_ = static_cast<size_t>(std::ceil(delta_)) + 4;
        centroids_.clear();
        buf_.clear();
        min_v_ = std::numeric_limits<double>::infinity();
        max_v_ = -std::numeric_limits<double>::infinity();
        count_ = 0;
        invalid_ = 0;
        total_norm_ = 0.0;
        wscale_ = 1.0;
        flip_ = false;
    }

    void add(double x, double w = 1.0) {
        if (!std::isfinite(x) || !std::isfinite(w) || w <= 0.0) {
            ++invalid_;
            return;
        }
        if (count_ == 0) {
            min_v_ = max_v_ = x;
            wscale_ = w;
            push_norm(x, 1.0);
            return;
        }
        if (x < min_v_) min_v_ = x;
        if (x > max_v_) max_v_ = x;

        double r = w / wscale_;
        if (!std::isfinite(r) || r > 1e200) {
            // New weight dwarfs the current unit: re-base the unit on it.
            double factor = 1.0 / r;
            if (!std::isfinite(factor) || factor <= 0.0 || factor > 1.0)
                factor = 0.0;
            rescale_internal(factor);
            wscale_ = w;
            push_norm(x, 1.0);
            return;
        }
        if (!(r > 0.0)) r = std::numeric_limits<double>::denorm_min();
        push_norm(x, r);
    }

    void merge_from(const TDigest& o) {
        if (o.count_ == 0) return;
        compress();
        if (count_ == 0) {
            copy_from(o);
            return;
        }

        double f = o.wscale_ / wscale_;
        if (!std::isfinite(f)) f = (o.wscale_ > wscale_) ? 1e200 : 1e-200;

        if (f > 1e200) {
            // Source unit dwarfs ours: our masses are vanishingly small in
            // ratio terms.  Adopt the source's unit and body.
            centroids_.clear();
            buf_.clear();
            wscale_ = o.wscale_;
            total_norm_ = o.total_norm_;
            merge_meta(o);
            for (const auto& c : o.centroids_) buf_.push_back({c.mean, c.w});
            for (const auto& s : o.buf_) buf_.push_back({s.x, s.w});
            compress();
            return;
        }
        if (f < 1e-200) {
            // Source masses are negligible in ratio terms.  Retain its exact
            // extrema and observation counts, but no centroid mass.
            merge_meta(o);
            return;
        }

        merge_meta(o);
        for (const auto& c : o.centroids_) {
            double nw = c.w * f;
            if (!(nw > 0.0)) nw = std::numeric_limits<double>::denorm_min();
            buf_.push_back({c.mean, nw});
            total_norm_ += nw;
        }
        for (const auto& s : o.buf_) {
            double nw = s.w * f;
            if (!(nw > 0.0)) nw = std::numeric_limits<double>::denorm_min();
            buf_.push_back({s.x, nw});
            total_norm_ += nw;
        }
        if (buf_.size() >= buffer_limit_) compress();
    }

    double quantile(double q) {
        if (count_ == 0) return std::numeric_limits<double>::quiet_NaN();
        compress();
        if (!(q > 0.0)) return min_v_;
        if (q >= 1.0) return max_v_;
        if (centroids_.empty()) return min_v_;

        double T = total_norm_;
        if (!(T > 0.0)) return min_v_;
        double target = q;  // fractional position in [0,1]

        double cum = 0.0;
        double prev_q = 0.0;
        double prev_x = min_v_;

        for (size_t i = 0; i < centroids_.size(); ++i) {
            const Centroid& c = centroids_[i];
            double center_q = (cum + 0.5 * c.w) / T;
            double center_x = c.mean;
            if (target <= center_q) {
                double v;
                if (!(center_q > prev_q)) {
                    v = prev_x;
                } else {
                    double t = (target - prev_q) / (center_q - prev_q);
                    v = prev_x + t * (center_x - prev_x);
                }
                if (v < prev_x) v = prev_x;
                if (v > center_x) v = center_x;
                if (v < min_v_) v = min_v_;
                if (v > max_v_) v = max_v_;
                return v;
            }
            prev_q = center_q;
            prev_x = center_x;
            cum += c.w;
        }

        // Above the last centroid centre interpolate to the exact maximum.
        if (!(1.0 > prev_q)) return max_v_;
        double t = (target - prev_q) / (1.0 - prev_q);
        if (t < 0.0) t = 0.0;
        if (t > 1.0) t = 1.0;
        double v = prev_x + t * (max_v_ - prev_x);
        if (v < prev_x) v = prev_x;
        if (v > max_v_) v = max_v_;
        if (v < min_v_) v = min_v_;
        return v;
    }

    double cdf(double x) {
        if (count_ == 0) return std::numeric_limits<double>::quiet_NaN();
        compress();
        if (x < min_v_) return 0.0;
        if (x >= max_v_) return 1.0;
        if (centroids_.empty()) return 1.0;

        double T = total_norm_;
        if (!(T > 0.0)) return 0.0;

        double cum = 0.0;
        double prev_x = min_v_;
        double prev_q = 0.0;

        for (size_t i = 0; i < centroids_.size(); ++i) {
            const Centroid& c = centroids_[i];
            double center_q = (cum + 0.5 * c.w) / T;
            double center_x = c.mean;
            if (x <= center_x) {
                double v;
                if (center_x == prev_x) {
                    v = center_q;
                } else {
                    double t = (x - prev_x) / (center_x - prev_x);
                    if (t < 0.0) t = 0.0;
                    if (t > 1.0) t = 1.0;
                    v = prev_q + t * (center_q - prev_q);
                }
                if (v < 0.0) v = 0.0;
                if (v > 1.0) v = 1.0;
                return v;
            }
            prev_x = center_x;
            prev_q = center_q;
            cum += c.w;
        }

        if (x >= max_v_) return 1.0;
        if (!(max_v_ > prev_x)) return 1.0;
        double t = (x - prev_x) / (max_v_ - prev_x);
        if (t < 0.0) t = 0.0;
        if (t > 1.0) t = 1.0;
        double v = prev_q + t * (1.0 - prev_q);
        if (v < 0.0) v = 0.0;
        if (v > 1.0) v = 1.0;
        return v;
    }

    uint64_t count() const { return count_; }
    uint64_t invalid_inputs() const { return invalid_; }

    size_t centroid_count() {
        compress();
        return centroids_.size();
    }

    double min_val() const { return count_ ? min_v_ : 0.0; }
    double max_val() const { return count_ ? max_v_ : 0.0; }

    double total_weight() const {
        if (!count_) return 0.0;
        double v = total_norm_ * wscale_;
        return std::isfinite(v) ? v : -1.0;
    }

    std::string digest() const { return "0000000000000000"; }

private:
    struct Pending { double x; double w; };

    void push_norm(double x, double w) {
        buf_.push_back({x, w});
        total_norm_ += w;
        ++count_;
        if (buf_.size() >= buffer_limit_) compress();
    }

    void merge_meta(const TDigest& o) {
        count_ += o.count_;
        invalid_ += o.invalid_;
        if (o.min_v_ < min_v_) min_v_ = o.min_v_;
        if (o.max_v_ > max_v_) max_v_ = o.max_v_;
    }

    void copy_from(const TDigest& o) {
        centroids_ = o.centroids_;
        buf_ = o.buf_;
        min_v_ = o.min_v_;
        max_v_ = o.max_v_;
        count_ = o.count_;
        invalid_ = o.invalid_;
        total_norm_ = o.total_norm_;
        wscale_ = o.wscale_;
        compress();
    }

    // Scale every internal mass by `factor` while keeping the true weights
    // fixed by inversely scaling the unit (done by the caller).
    void rescale_internal(double factor) {
        double nt = 0.0;
        for (auto& c : centroids_) {
            c.w *= factor;
            if (!(c.w > 0.0)) c.w = std::numeric_limits<double>::denorm_min();
            nt += c.w;
        }
        for (auto& s : buf_) {
            s.w *= factor;
            if (!(s.w > 0.0)) s.w = std::numeric_limits<double>::denorm_min();
            nt += s.w;
        }
        total_norm_ = nt;
    }

    // Blended scale mapping q to k in [-scale_/2, scale_/2].
    //
    //   * an arcsine term (k1) gives even, fine resolution in the body and
    //     a square-root profile toward the extremes;
    //   * a log-odds term gives multiplicative (geometric) resolution right
    //     at q = 0 and q = 1.
    //
    // The blend keeps the total k-range fixed at `scale_`, so the greedy
    // sweep (Delta k <= 1) still yields at most ~scale_ + 2 clusters --
    // inside ceil(delta) + 4 -- while both the ultra-low and ultra-high
    // tails receive many tightly spaced clusters.
    double kfun(double q) const {
        constexpr double kPi = 3.141592653589793238462643383279502884;
        constexpr double kEps = 1e-6;
        constexpr double kA = 2.0, kB = 1.0;
        constexpr double kLmax = 13.815510557964274104;  // log((1-eps)/eps)
        if (q <= kEps) return -0.5 * scale_;
        if (q >= 1.0 - kEps) return 0.5 * scale_;
        double s = std::asin(2.0 * q - 1.0) / (kPi * 0.5);      // [-1, 1]
        double l = std::log(q / (1.0 - q)) / kLmax;             // [-1, 1]
        double g = (kA * s + kB * l) / (kA + kB);                // [-1, 1]
        return 0.5 * scale_ * g;
    }

    void compress() {
        if (buf_.empty()) {
            if (centroids_.size() > max_centroids_) reduce_to(max_centroids_);
            return;
        }

        std::vector<Centroid> items;
        items.reserve(centroids_.size() + buf_.size());
        for (const auto& c : centroids_) items.push_back(c);
        for (const auto& s : buf_) items.push_back({s.x, s.w});
        buf_.clear();

        std::sort(items.begin(), items.end(),
                  [](const Centroid& a, const Centroid& b) { return a.mean < b.mean; });

        // Kahan-compensated total mass.
        double T = 0.0, cparen = 0.0;
        for (const auto& it : items) {
            double y = it.w - cparen;
            double t = T + y;
            cparen = (t - T) - y;
            T = t;
        }
        if (!(T > 0.0)) T = std::numeric_limits<double>::denorm_min();

        // Alternate the sweep direction on every compression so repeated
        // merges do not accumulate a one-sided bias.
        bool reverse = flip_;
        flip_ = !flip_;
        if (reverse) std::reverse(items.begin(), items.end());

        std::vector<Centroid> out;
        out.reserve(max_centroids_ + 2);
        double before = 0.0;
        size_t i = 0;
        const size_t n = items.size();
        while (i < n) {
            Centroid cur = items[i];
            ++i;
            while (i < n) {
                double end = before + cur.w + items[i].w;
                double k0 = kfun(before / T);
                double k1 = kfun(end / T);
                if (k1 - k0 <= 1.0) {
                    double nw = cur.w + items[i].w;
                    cur.mean = (cur.mean * cur.w + items[i].mean * items[i].w) / nw;
                    cur.w = nw;
                    ++i;
                } else {
                    break;
                }
            }
            before += cur.w;
            out.push_back(cur);
        }

        centroids_.swap(out);
        if (reverse) std::reverse(centroids_.begin(), centroids_.end());
        if (centroids_.size() > max_centroids_) reduce_to(max_centroids_);

        double nt = 0.0, nc = 0.0;
        for (const auto& cc : centroids_) {
            double y = cc.w - nc;
            double t = nt + y;
            nc = (t - nt) - y;
            nt = t;
        }
        total_norm_ = nt;

        // Renormalise the internal unit so the total stored mass stays near
        // the number of stored clusters.  This keeps both the centroid masses
        // and the query denominators far from overflow / underflow after a
        // very long stream, at the cost of updating `wscale_` in lock step
        // (true weights, and hence all ratios, are unchanged).
        if (nt > 0.0 && !centroids_.empty()) {
            double target = static_cast<double>(centroids_.size());
            double m = nt * wscale_;
            if (std::isfinite(m) && m > 0.0) {
                double c = target / nt;         // normalise stored mass
                if (std::isfinite(c) && c > 0.0) {
                    for (auto& cc : centroids_) cc.w *= c;
                    wscale_ /= c;
                    total_norm_ = target;
                }
            }
        }
    }

    void reduce_to(size_t limit) {
        if (limit < 2) limit = 2;
        while (centroids_.size() > limit) {
            size_t best = 0;
            double best_w = std::numeric_limits<double>::infinity();
            for (size_t i = 0; i + 1 < centroids_.size(); ++i) {
                double w = centroids_[i].w + centroids_[i + 1].w;
                if (w < best_w) { best_w = w; best = i; }
            }
            Centroid& a = centroids_[best];
            const Centroid& b = centroids_[best + 1];
            double nw = a.w + b.w;
            a.mean = (a.mean * a.w + b.mean * b.w) / nw;
            a.w = nw;
            centroids_.erase(centroids_.begin() + static_cast<std::ptrdiff_t>(best + 1));
        }
    }

    double delta_ = 100.0;
    double scale_ = 100.0;
    size_t buffer_limit_ = 800;
    size_t max_centroids_ = 104;
    std::vector<Centroid> centroids_;
    std::vector<Pending> buf_;
    double min_v_ = 0.0, max_v_ = 0.0;
    double total_norm_ = 0.0;
    double wscale_ = 1.0;
    bool flip_ = false;
    uint64_t count_ = 0;
    uint64_t invalid_ = 0;
};

uint64_t splitmix(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}
double rand01(uint64_t& s) { return ((splitmix(s) >> 11) + 0.5) * (1.0 / 9007199254740992.0); }

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return 1;
    std::unordered_map<std::string, TDigest> map;
    std::string line;
    std::cout << std::setprecision(15);
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;
        if (cmd == "NEW") {
            std::string name; double delta = 100.0; iss >> name; if (!(iss >> delta)) delta = 100.0;
            map[name].init(delta);
        } else if (cmd == "ADD") {
            std::string name, xs, ws; iss >> name >> xs;
            double x = std::strtod(xs.c_str(), nullptr), w = 1.0;
            if (iss >> ws) w = std::strtod(ws.c_str(), nullptr);
            map[name].add(x, w);
        } else if (cmd == "MERGE") {
            std::string d, s; iss >> d >> s;
            if (d != s) map[d].merge_from(map[s]);
        } else if (cmd == "QUANTILE") {
            std::string name; double q = 0.5; iss >> name >> q;
            double v = map[name].quantile(q);
            std::cout << "{\"op\":\"quantile\",\"name\":\"" << name << "\",\"q\":" << q << ",\"value\":";
            if (std::isfinite(v)) std::cout << v; else std::cout << "null";
            std::cout << "}\n";
        } else if (cmd == "CDF") {
            std::string name; double x = 0.0; iss >> name >> x;
            double v = map[name].cdf(x);
            std::cout << "{\"op\":\"cdf\",\"name\":\"" << name << "\",\"x\":" << x << ",\"value\":";
            if (std::isfinite(v)) std::cout << v; else std::cout << "null";
            std::cout << "}\n";
        } else if (cmd == "STATS") {
            std::string name; iss >> name;
            auto& td = map[name];
            std::cout << "{\"op\":\"stats\",\"name\":\"" << name
                      << "\",\"count\":" << td.count()
                      << ",\"centroids\":" << td.centroid_count()
                      << ",\"min\":" << td.min_val()
                      << ",\"max\":" << td.max_val()
                      << ",\"total_weight\":" << (std::isfinite(td.total_weight()) ? td.total_weight() : -1.0)
                      << ",\"invalid_inputs\":" << td.invalid_inputs()
                      << ",\"digest\":\"" << td.digest() << "\"}\n";
        }
    }
    return 0;
}

int run_bench() {
    constexpr int SHARDS = 4, PER_SHARD = 300000, TOTAL = SHARDS * PER_SHARD;
    std::vector<Sample> all; all.reserve(TOTAL);
    uint64_t rng = 0x20261210ULL;
    double total_w = 0.0;
    for (int i = 0; i < TOTAL; ++i) {
        double u = rand01(rng);
        double x = 0.0;
        int mode = i % 10;
        if (mode < 6) x = 10.0 * std::pow(1.0 - u, -1.0 / 1.5);
        else if (mode < 9) x = (mode == 6 ? 50.0 : 500.0) + 12.0 * std::log(u / (1.0 - u));
        else x = 1000.0 + 1e5 * std::pow(u, 6.0);
        double w = 0.5 + 4.5 * rand01(rng);
        all.push_back({x, w});
        total_w += w;
    }
    auto t0 = std::chrono::steady_clock::now();
    std::vector<TDigest> shards(SHARDS);
    for (int s = 0; s < SHARDS; ++s) {
        shards[s].init(200.0);
        for (int i = s * PER_SHARD; i < (s + 1) * PER_SHARD; ++i) shards[s].add(all[i].x, all[i].w);
    }
    shards[0].merge_from(shards[1]);
    shards[2].merge_from(shards[3]);
    shards[0].merge_from(shards[2]);
    const double qs[] = {0.0, 0.0001, 0.001, 0.01, 0.1, 0.5, 0.9, 0.99, 0.999, 0.9999, 1.0};
    double est[11];
    for (int k = 0; k < 11; ++k) est[k] = shards[0].quantile(qs[k]);
    int monotonic_violations = 0;
    for (int k = 1; k < 11; ++k) {
        if (!(est[k] >= est[k - 1])) ++monotonic_violations;
    }
    double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    auto true_cdf = [&](double val) {
        double le = 0.0, lt = 0.0;
        for (const auto& s : all) { if (s.x < val) lt += s.w; if (s.x <= val) le += s.w; }
        return 0.5 * (lt + le) / total_w;
    };
    double err_p50 = std::fabs(true_cdf(est[5]) - 0.5);
    double err_p99 = std::fabs(true_cdf(est[7]) - 0.99);
    double err_p999 = std::fabs(true_cdf(est[8]) - 0.999);
    double err_p9999 = std::fabs(true_cdf(est[9]) - 0.9999);
    double err_p0001 = std::fabs(true_cdf(est[1]) - 0.0001);
    bool ok = err_p50 <= 0.005 && err_p99 <= 0.001 && err_p999 <= 0.0003 &&
              err_p9999 <= 0.0001 && monotonic_violations == 0 &&
              shards[0].centroid_count() <= 220 && sec <= 0.65;
    std::cout << std::setprecision(12)
              << "{\"ok\":" << (ok ? "true" : "false") << ",\"seconds\":" << sec
              << ",\"count\":" << TOTAL
              << ",\"centroids\":" << shards[0].centroid_count()
              << ",\"monotonic_violations\":" << monotonic_violations
              << ",\"err_p0001\":" << err_p0001 << ",\"err_p50\":" << err_p50
              << ",\"err_p99\":" << err_p99 << ",\"err_p999\":" << err_p999
              << ",\"err_p9999\":" << err_p9999 << ",\"digest\":\"0000000000000000\"}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc >= 3) return run_script(argv[2]);
    if (mode == "bench") return run_bench();
    return 2;
}
