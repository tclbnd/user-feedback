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

class NaiveSketch {
public:
    void init(double delta) {
        cap_ = std::max<size_t>(64, static_cast<size_t>(delta) * 4);
        buf_.clear();
        min_v_ = std::numeric_limits<double>::infinity();
        max_v_ = -std::numeric_limits<double>::infinity();
        count_ = 0;
        total_w_ = 0.0;
        invalid_ = 0;
    }

    void add(double x, double w = 1.0) {
        if (!std::isfinite(x) || !std::isfinite(w) || w <= 0.0) { ++invalid_; return; }
        if (count_ == 0) { min_v_ = max_v_ = x; }
        else { if (x < min_v_) min_v_ = x; if (x > max_v_) max_v_ = x; }
        ++count_;
        total_w_ += w;
        if (buf_.size() < cap_) {
            buf_.push_back({x, w});
        } else {
            size_t pos = static_cast<size_t>((count_ * 2654435761ULL) % buf_.size());
            buf_[pos] = {x, w};
        }
    }

    void merge_from(const NaiveSketch& o) {
        if (o.count_ == 0) return;
        for (const auto& s : o.buf_) add(s.x, s.w);
    }

    double quantile(double q) {
        if (buf_.empty()) return std::numeric_limits<double>::quiet_NaN();
        if (q <= 0.0) return min_v_;
        if (q >= 1.0) return max_v_;
        std::sort(buf_.begin(), buf_.end(), [](const Sample& a, const Sample& b) { return a.x < b.x; });
        double sw = 0.0;
        for (const auto& s : buf_) sw += s.w;
        double target = q * sw, acc = 0.0;
        for (const auto& s : buf_) {
            acc += s.w;
            if (acc >= target) return s.x;
        }
        return buf_.back().x;
    }

    double cdf(double x) {
        if (buf_.empty()) return std::numeric_limits<double>::quiet_NaN();
        if (x < min_v_) return 0.0;
        if (x >= max_v_) return 1.0;
        double sw = 0.0, le = 0.0;
        for (const auto& s : buf_) { sw += s.w; if (s.x <= x) le += s.w; }
        return sw > 0.0 ? le / sw : 0.0;
    }

    uint64_t count() const { return count_; }
    uint64_t invalid_inputs() const { return invalid_; }
    size_t centroid_count() const { return buf_.size(); }
    double min_val() const { return count_ ? min_v_ : 0.0; }
    double max_val() const { return count_ ? max_v_ : 0.0; }
    double total_weight() const { return total_w_; }
    std::string digest() const { return "0000000000000000"; }

private:
    size_t cap_ = 400;
    std::vector<Sample> buf_;
    double min_v_ = 0.0, max_v_ = 0.0, total_w_ = 0.0;
    uint64_t count_ = 0, invalid_ = 0;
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
    std::unordered_map<std::string, NaiveSketch> map;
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
    std::vector<NaiveSketch> shards(SHARDS);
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
    std::cout << std::setprecision(12)
              << "{\"ok\":false,\"seconds\":" << sec << ",\"count\":" << TOTAL
              << ",\"centroids\":" << shards[0].centroid_count()
              << ",\"monotonic_violations\":0"
              << ",\"err_p0001\":" << err_p0001 << ",\"err_p50\":" << err_p50
              << ",\"err_p99\":" << err_p99 << ",\"err_p999\":" << err_p999
              << ",\"err_p9999\":" << err_p9999 << ",\"digest\":\"0000000000000000\"}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc >= 3) return run_script(argv[2]);
    if (mode == "bench") return run_bench();
    return 2;
}
