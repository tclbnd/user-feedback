// quiccong - zero-dependency deterministic transport loss detection,
// PTO and CUBIC congestion control simulator (RFC 9000 / 9002 / 9438).
//
// Pure C++17, no external dependencies.

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

#if defined(__linux__) || defined(__APPLE__)
#include <sys/resource.h>
#endif

namespace {

constexpr uint64_t U64_MAX = std::numeric_limits<uint64_t>::max();

struct Config {
    uint64_t mss = 1200;
    uint64_t init_cwnd_pkts = 10;
    uint64_t max_ack_delay = 25;
    uint64_t init_rtt = 333;
};

enum class PktState : uint8_t { SENT = 0, ACKED = 1, LOST = 2 };

struct Packet {
    uint64_t pkt_num;
    uint64_t bytes;
    uint64_t sent_time;
    bool ack_eliciting;
    PktState state;
};

// Strict unsigned integer parse: rejects signs, whitespace-only tokens,
// trailing junk and overflows.
bool parseU64(const std::string& s, uint64_t& out) {
    if (s.empty()) return false;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
    }
    uint64_t v = 0;
    for (char c : s) {
        uint64_t d = static_cast<uint64_t>(c - '0');
        if (v > (U64_MAX - d) / 10ULL) return false;
        v = v * 10ULL + d;
    }
    out = v;
    return true;
}

class Engine {
public:
    explicit Engine(const Config& c)
        : cfg_(c),
          smoothed_rtt_(static_cast<double>(c.init_rtt)),
          rttvar_(static_cast<double>(c.init_rtt) / 2.0),
          min_rtt_(static_cast<double>(c.init_rtt)),
          latest_rtt_(static_cast<double>(c.init_rtt)),
          cwnd_(c.init_cwnd_pkts * c.mss),
          ssthresh_(U64_MAX),
          min_cwnd_(2 * c.mss) {}

    uint64_t now() const { return now_; }

    // Advance the simulation clock; backwards time is rejected.
    bool advance(uint64_t t) {
        if (t < now_) return false;
        now_ = t;
        return true;
    }

    bool send(uint64_t time_ms, uint64_t pkt_num, uint64_t bytes,
              uint64_t eliciting) {
        if (!advance(time_ms)) return false;
        if (pkt_num != next_pkt_num_) return false;
        if (bytes < 1) return false;
        if (eliciting > 1) return false;
        bool ae = (eliciting == 1);
        packets_.push_back(
            Packet{pkt_num, bytes, time_ms, ae, PktState::SENT});
        if (ae) {
            bytes_in_flight_ += bytes;
            last_ae_sent_time_ = time_ms;
            has_last_ae_ = true;
        }
        ++next_pkt_num_;
        return true;
    }

    // RFC 9000 19.3.1 ACK range decoding; any underflow is invalid.
    bool ack(uint64_t time_ms, const std::vector<uint64_t>& tok,
             uint64_t& newly_acked_out) {
        constexpr size_t kFixed = 3; // largest_acked, ack_delay, first_range
        if (tok.size() < kFixed) return false;
        if ((tok.size() - kFixed) % 2 != 0) return false;
        if (!advance(time_ms)) return false;

        uint64_t largest = tok[0];
        uint64_t ack_delay = tok[1];

        struct Interval {
            uint64_t lo, hi;
        };
        std::vector<Interval> intervals;
        uint64_t first_range = tok[2];
        if (first_range > largest) return false;
        uint64_t lo = largest - first_range;
        intervals.push_back(Interval{lo, largest});
        uint64_t smallest = lo;
        for (size_t i = kFixed; i < tok.size(); i += 2) {
            uint64_t gap = tok[i];
            uint64_t range = tok[i + 1];
            uint64_t skip = gap + 2;
            if (skip > smallest) return false; // hi would underflow
            uint64_t hi = smallest - skip;
            if (range > hi) return false;      // lo would underflow
            lo = hi - range;
            intervals.push_back(Interval{lo, hi});
            smallest = lo;
        }

        // Locate the largest acked packet in the tracking structure.
        auto lit = lowerBoundPkt(largest);
        bool largest_newly_acked =
            (lit != packets_.end() && lit->pkt_num == largest &&
             lit->state == PktState::SENT);

        uint64_t newly_acked = 0;
        uint64_t newly_acked_ae_bytes = 0;
        bool any_new_ae = false;
        // A new ACK frame opens a fresh congestion episode; losses caused by
        // this frame are measured independently of any prior TICK episode.
        cong_episode_open_ = false;
        cong_episode_min_sent_ = U64_MAX;
        cong_episode_max_sent_ = 0;
        for (const auto& iv : intervals) {
            auto it = lowerBoundPkt(iv.lo);
            for (; it != packets_.end() && it->pkt_num <= iv.hi; ++it) {
                if (it->state != PktState::SENT) continue;
                it->state = PktState::ACKED;
                ++newly_acked;
                if (it->ack_eliciting) {
                    bytes_in_flight_ -= it->bytes;
                    newly_acked_ae_bytes += it->bytes;
                    any_new_ae = true;
                }
            }
        }
        newly_acked_out = newly_acked;
        acked_pkts_ += newly_acked;
        if (largest_newly_acked) {
            have_largest_acked_ = true;
            current_largest_acked_ = largest;
        }

        // RTT sample: only when largest_acked is newly acked and at least
        // one newly acked packet is ack-eliciting.
        if (largest_newly_acked && any_new_ae) {
            auto pit = lowerBoundPkt(largest);
            double sample =
                static_cast<double>(now_ - pit->sent_time);
            // A sample larger than the current PTO timer means the packet
            // predates a connectivity black hole; per RFC 9002 it must not
            // perturb the RTT estimator (latest_rtt is still refreshed for
            // loss-delay purposes).
            double pto_timer =
                smoothed_rtt_ + std::max(4.0 * rttvar_, 1.0) +
                static_cast<double>(cfg_.max_ack_delay);
            if (!have_rtt_sample_ || sample <= pto_timer) {
                updateRtt(sample, ack_delay);
            } else {
                latest_rtt_ = sample;
            }
        }

        // RFC 9002 6.1 packet threshold + time threshold loss detection.
        detectLosses(/*packet_threshold=*/true, current_largest_acked_);

        // Window growth from newly acknowledged bytes, after loss handling.
        if (newly_acked_ae_bytes > 0) {
            growWindow(newly_acked_ae_bytes);
        }

        // Receiving any newly acked ack-eliciting packet resets PTO backoff.
        if (any_new_ae) {
            pto_count_ = 0;
            has_last_pto_ = false;
        }

        pruneResolved();
        return true;
    }

    bool tick(uint64_t time_ms) {
        if (!advance(time_ms)) return false;
        // Time-threshold loss first (no packet threshold on TICK).
        detectLosses(/*packet_threshold=*/false, current_largest_acked_);
        // Then fire any due PTO timers, with exponential backoff.
        while (hasInFlightAckEliciting()) {
            uint64_t base = ptoBaseTime();
            uint64_t interval = currentPtoInterval();
            if (interval > U64_MAX - base) break;
            uint64_t deadline = base + interval;
            if (deadline > now_) break;
            pto_count_ = std::min(pto_count_ + 1, 20u);
            ++pto_events_;
            last_pto_time_ = deadline;
            has_last_pto_ = true;
        }
        pruneResolved();
        return true;
    }

    void statJson(std::string& out) const {
        char buf[512];
        double pto = static_cast<double>(currentPtoInterval());
        std::snprintf(
            buf, sizeof(buf),
            "{\"ok\":true,\"time_ms\":%llu,\"cwnd\":%llu,\"ssthresh\":%llu,"
            "\"bytes_in_flight\":%llu,\"smoothed_rtt_ms\":%.3f,"
            "\"rttvar_ms\":%.3f,\"min_rtt_ms\":%.3f,\"pto_ms\":%.3f,"
            "\"pto_count\":%u,\"pto_events\":%llu,\"acked_pkts\":%llu,"
            "\"lost_pkts\":%llu,\"congestion_events\":%llu,"
            "\"persistent_congestion_events\":%llu}",
            static_cast<unsigned long long>(now_),
            static_cast<unsigned long long>(cwnd_),
            static_cast<unsigned long long>(ssthresh_),
            static_cast<unsigned long long>(bytes_in_flight_),
            smoothed_rtt_, rttvar_, min_rtt_, pto,
            static_cast<unsigned>(pto_count_),
            static_cast<unsigned long long>(pto_events_),
            static_cast<unsigned long long>(acked_pkts_),
            static_cast<unsigned long long>(lost_pkts_),
            static_cast<unsigned long long>(congestion_events_),
            static_cast<unsigned long long>(persistent_events_));
        out.assign(buf);
    }

    // ---- benchmark accessors / helpers ----
    uint64_t bytesInFlight() const { return bytes_in_flight_; }
    uint64_t cwnd() const { return cwnd_; }
    uint64_t minCwnd() const { return min_cwnd_; }
    uint64_t sentCount() const { return next_pkt_num_; }
    uint64_t ackedCount() const { return acked_pkts_; }
    uint64_t lostCount() const { return lost_pkts_; }
    uint64_t congestionEvents() const { return congestion_events_; }
    uint64_t persistentEvents() const { return persistent_events_; }
    uint64_t ptoEvents() const { return pto_events_; }
    size_t trackedPackets() const { return packets_.size(); }

    bool allResolved() const {
        for (const auto& p : packets_) {
            if (p.state == PktState::SENT) return false;
        }
        return bytes_in_flight_ == 0;
    }

    uint64_t recomputeInFlightBytes() const {
        uint64_t v = 0;
        for (const auto& p : packets_) {
            if (p.state == PktState::SENT && p.ack_eliciting) v += p.bytes;
        }
        return v;
    }

    uint64_t checksumState() const {
        uint64_t h = 1469598103934665603ULL; // FNV-1a 64
        auto mix = [&](uint64_t v) {
            for (int i = 0; i < 8; ++i) {
                h ^= (v >> (8 * i)) & 0xFFULL;
                h *= 1099511628211ULL;
            }
        };
        mix(now_);
        mix(cwnd_);
        mix(ssthresh_);
        mix(bytes_in_flight_);
        mix(acked_pkts_);
        mix(lost_pkts_);
        mix(congestion_events_);
        mix(persistent_events_);
        mix(pto_events_);
        mix(static_cast<uint64_t>(pto_count_));
        for (const auto& p : packets_) {
            if (p.state == PktState::SENT) {
                mix(p.pkt_num);
                mix(p.bytes);
                mix(p.sent_time);
            }
        }
        return h;
    }

private:
    Config cfg_;
    std::deque<Packet> packets_;

    uint64_t now_ = 0;
    uint64_t next_pkt_num_ = 0;
    uint64_t current_largest_acked_ = 0;
    bool have_largest_acked_ = false;

    uint64_t bytes_in_flight_ = 0;

    // RTT estimator (RFC 9002 5.3).
    double smoothed_rtt_;
    double rttvar_;
    double min_rtt_;
    double latest_rtt_;
    bool have_rtt_sample_ = false;

    // CUBIC / recovery state (RFC 9002 7, RFC 9438).
    uint64_t cwnd_;
    uint64_t ssthresh_;
    uint64_t min_cwnd_;
    uint64_t recovery_start_ = 0;
    bool ever_in_recovery_ = false;
    uint64_t w_max_ = 0;
    double k_sec_ = 0.0;
    uint64_t epoch_start_ = 0;
    bool epoch_valid_ = false;

    // PTO state (RFC 9002 6.2).
    uint64_t last_ae_sent_time_ = 0;
    bool has_last_ae_ = false;
    uint64_t last_pto_time_ = 0;
    bool has_last_pto_ = false;
    uint32_t pto_count_ = 0;

    // Statistics.
    uint64_t acked_pkts_ = 0;
    uint64_t lost_pkts_ = 0;
    uint64_t congestion_events_ = 0;
    uint64_t persistent_events_ = 0;
    uint64_t pto_events_ = 0;

    // Bounds of the current congestion episode, spanning losses detected
    // across several TICK/ACK calls. Reset whenever a fresh ACK frame
    // acknowledges new packets.
    uint64_t cong_episode_min_sent_ = U64_MAX;
    uint64_t cong_episode_max_sent_ = 0;
    bool cong_episode_open_ = false;

    std::deque<Packet>::iterator lowerBoundPkt(uint64_t num) {
        auto it = packets_.begin();
        auto end = packets_.end();
        size_t n = static_cast<size_t>(end - it);
        while (n > 0) {
            size_t step = n / 2;
            auto mid = it + step;
            if (mid->pkt_num < num) {
                it = mid + 1;
                n -= step + 1;
            } else {
                n = step;
            }
        }
        return it;
    }

    void updateRtt(double sample, uint64_t ack_delay) {
        latest_rtt_ = sample;
        if (!have_rtt_sample_) {
            have_rtt_sample_ = true;
            min_rtt_ = sample;
            smoothed_rtt_ = sample;
            rttvar_ = sample / 2.0;
            return;
        }
        if (sample < min_rtt_) min_rtt_ = sample;
        double adj_delay =
            static_cast<double>(std::min(ack_delay, cfg_.max_ack_delay));
        double adj_rtt = sample;
        if (sample >= min_rtt_ + adj_delay) adj_rtt = sample - adj_delay;
        rttvar_ = 0.75 * rttvar_ +
                  0.25 * std::fabs(smoothed_rtt_ - adj_rtt);
        smoothed_rtt_ = 0.875 * smoothed_rtt_ + 0.125 * adj_rtt;
    }

    double lossDelay() const {
        double base = std::max(latest_rtt_, smoothed_rtt_);
        return std::max(1.125 * base, 1.0);
    }

    // Finds and processes losses. On ACK paths the packet threshold
    // applies; on TICK paths only the time threshold applies. `largest`
    // is the largest packet number acknowledged so far (0 when none).
    void detectLosses(bool packet_threshold, uint64_t largest) {
        if (!have_largest_acked_) return;
        double delay = lossDelay();
        uint64_t max_lost_sent = 0;
        bool any_lost = false;

        for (auto& p : packets_) {
            if (p.state != PktState::SENT) continue;
            if (p.pkt_num >= largest) continue;
            bool by_pn =
                packet_threshold && (p.pkt_num + 3 <= largest);
            double deadline_ms =
                static_cast<double>(p.sent_time) + delay;
            bool by_time = static_cast<double>(now_) >= deadline_ms;
            if (by_pn || by_time) {
                p.state = PktState::LOST;
                if (p.ack_eliciting) bytes_in_flight_ -= p.bytes;
                ++lost_pkts_;
                any_lost = true;
                max_lost_sent = std::max(max_lost_sent, p.sent_time);
                if (!cong_episode_open_) {
                    cong_episode_open_ = true;
                    cong_episode_min_sent_ = p.sent_time;
                    cong_episode_max_sent_ = p.sent_time;
                } else {
                    cong_episode_min_sent_ =
                        std::min(cong_episode_min_sent_, p.sent_time);
                    cong_episode_max_sent_ =
                        std::max(cong_episode_max_sent_, p.sent_time);
                }
            }
        }

        if (!any_lost) return;

        // A new congestion event fires only when the newest lost packet
        // was sent after the current recovery window started, so a single
        // loss round never cuts the window more than once.
        if (!ever_in_recovery_ || max_lost_sent > recovery_start_) {
            ++congestion_events_;
            ever_in_recovery_ = true;
            recovery_start_ = now_;
            w_max_ = cwnd_;
            uint64_t reduced = static_cast<uint64_t>(
                std::floor(0.7 * static_cast<double>(cwnd_)));
            cwnd_ = std::max(min_cwnd_, reduced);
            ssthresh_ = cwnd_;
            k_sec_ = std::cbrt(static_cast<double>(w_max_) * 0.3 /
                               (0.4 * static_cast<double>(cfg_.mss)));
            epoch_start_ = now_;
            epoch_valid_ = true;
        }

        // Persistent congestion (RFC 9002 7.6.2): the current congestion
        // episode spans at least 3 * unbacked PTO duration between its
        // earliest and latest lost packets.
        if (have_rtt_sample_ && cong_episode_open_) {
            double pto_base =
                smoothed_rtt_ + std::max(4.0 * rttvar_, 1.0) +
                static_cast<double>(cfg_.max_ack_delay);
            double span =
                static_cast<double>(cong_episode_max_sent_) -
                static_cast<double>(cong_episode_min_sent_);
            if (span >= 3.0 * pto_base) {
                ++persistent_events_;
                cwnd_ = min_cwnd_;
                ssthresh_ = min_cwnd_;
                recovery_start_ = now_;
                ever_in_recovery_ = true;
                cong_episode_open_ = false;
            }
        }
    }

    void growWindow(uint64_t acked_bytes) {
        (void)acked_bytes;
        uint64_t eligible = 0;
        for (const auto& p : packets_) {
            if (p.state == PktState::ACKED && p.ack_eliciting &&
                (!ever_in_recovery_ || p.sent_time > recovery_start_)) {
                eligible += p.bytes;
            }
        }
        if (eligible == 0) return;

        if (cwnd_ < ssthresh_) {
            // Slow start: grow by the acknowledged eligible bytes.
            cwnd_ += eligible;
            return;
        }

        // Congestion avoidance with CUBIC (RFC 9438), Reno floor guaranteed.
        if (!epoch_valid_) {
            epoch_start_ = now_;
            w_max_ = cwnd_;
            k_sec_ = std::cbrt(static_cast<double>(w_max_) * 0.3 /
                               (0.4 * static_cast<double>(cfg_.mss)));
            epoch_valid_ = true;
        }
        double t = static_cast<double>(now_ - epoch_start_) / 1000.0;
        double srtt_sec = smoothed_rtt_ / 1000.0;
        double dt = t + srtt_sec - k_sec_;
        double w_cubic =
            0.4 * static_cast<double>(cfg_.mss) * dt * dt * dt +
            static_cast<double>(w_max_);
        double reno =
            static_cast<double>(cfg_.mss) *
            static_cast<double>(eligible) / static_cast<double>(cwnd_);
        double inc = reno;
        if (w_cubic > static_cast<double>(cwnd_)) {
            double cubic_inc =
                (w_cubic - static_cast<double>(cwnd_)) /
                static_cast<double>(cwnd_) *
                static_cast<double>(eligible);
            inc = std::max(cubic_inc, reno);
        }
        cwnd_ += static_cast<uint64_t>(std::floor(inc));
    }

    void pruneResolved() {
        while (!packets_.empty() &&
               packets_.front().state != PktState::SENT) {
            packets_.pop_front();
        }
    }

    bool hasInFlightAckEliciting() const {
        for (const auto& p : packets_) {
            if (p.state == PktState::SENT && p.ack_eliciting) return true;
        }
        return false;
    }

    uint64_t ptoBaseTime() const {
        uint64_t base = 0;
        if (has_last_ae_) base = last_ae_sent_time_;
        if (has_last_pto_ && last_pto_time_ > base) base = last_pto_time_;
        return base;
    }

    uint64_t currentPtoInterval() const {
        double base =
            smoothed_rtt_ + std::max(4.0 * rttvar_, 1.0) +
            static_cast<double>(cfg_.max_ack_delay);
        uint32_t shift = std::min(pto_count_, 20u);
        double scaled = base * static_cast<double>(1ULL << shift);
        if (scaled > static_cast<double>(U64_MAX)) return U64_MAX;
        return static_cast<uint64_t>(scaled);
    }
};

void printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
}

int runSim(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        printInvalid();
        return 1;
    }

    Config cfg;
    bool config_seen = false;
    bool first_non_comment = true;
    Engine engine(cfg);
    bool engine_ready = false;

    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t start = line.find_first_not_of(" \t");
        if (start == std::string::npos) continue;
        if (line[start] == '#') continue;

        std::istringstream iss(line.substr(start));
        std::vector<std::string> words;
        std::string w;
        while (iss >> w) words.push_back(w);
        if (words.empty()) continue;
        const std::string& cmd = words[0];

        if (first_non_comment) {
            first_non_comment = false;
            if (cmd == "CONFIG") {
                if (config_seen || words.size() != 5) {
                    printInvalid();
                    return 1;
                }
                uint64_t mss, init_pkts, mad, irtt;
                if (!parseU64(words[1], mss) ||
                    !parseU64(words[2], init_pkts) ||
                    !parseU64(words[3], mad) ||
                    !parseU64(words[4], irtt) ||
                    mss < 64 || init_pkts < 2 || irtt < 1) {
                    printInvalid();
                    return 1;
                }
                cfg = Config{mss, init_pkts, mad, irtt};
                engine = Engine(cfg);
                engine_ready = true;
                config_seen = true;
                continue;
            }
            engine = Engine(cfg);
            engine_ready = true;
        }

        if (!engine_ready) {
            engine = Engine(cfg);
            engine_ready = true;
        }

        if (cmd == "CONFIG") {
            printInvalid();
            return 1;
        } else if (cmd == "SEND") {
            if (words.size() != 5) {
                printInvalid();
                return 1;
            }
            uint64_t t, pn, bytes, ae;
            if (!parseU64(words[1], t) || !parseU64(words[2], pn) ||
                !parseU64(words[3], bytes) ||
                !parseU64(words[4], ae)) {
                printInvalid();
                return 1;
            }
            if (!engine.send(t, pn, bytes, ae)) {
                printInvalid();
                return 1;
            }
        } else if (cmd == "ACK") {
            if (words.size() < 4) {
                printInvalid();
                return 1;
            }
            uint64_t t;
            if (!parseU64(words[1], t)) {
                printInvalid();
                return 1;
            }
            std::vector<uint64_t> nums;
            nums.reserve(words.size() - 2);
            for (size_t i = 2; i < words.size(); ++i) {
                uint64_t v;
                if (!parseU64(words[i], v)) {
                    printInvalid();
                    return 1;
                }
                nums.push_back(v);
            }
            uint64_t ignored = 0;
            if (!engine.ack(t, nums, ignored)) {
                printInvalid();
                return 1;
            }
        } else if (cmd == "TICK") {
            if (words.size() != 2) {
                printInvalid();
                return 1;
            }
            uint64_t t;
            if (!parseU64(words[1], t) || !engine.tick(t)) {
                printInvalid();
                return 1;
            }
        } else if (cmd == "STAT") {
            if (words.size() != 2) {
                printInvalid();
                return 1;
            }
            uint64_t t;
            if (!parseU64(words[1], t) || !engine.tick(t)) {
                printInvalid();
                return 1;
            }
            std::string out;
            engine.statJson(out);
            std::cout << out << '\n';
        } else {
            printInvalid();
            return 1;
        }
    }
    return 0;
}

uint64_t peakRssBytes() {
#if defined(__linux__) || defined(__APPLE__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
    return static_cast<uint64_t>(ru.ru_maxrss); // bytes on macOS
#else
    return static_cast<uint64_t>(ru.ru_maxrss) * 1024ULL; // KiB on Linux
#endif
#else
    return 0;
#endif
}

int runBench() {
    constexpr uint64_t kTotal = 200000;
    constexpr uint64_t kCycle = 100;
    constexpr uint64_t kCycles = kTotal / kCycle; // 2000

    Config cfg; // 1200 / 10 / 25 / 333
    Engine eng(cfg);

    auto t0 = std::chrono::steady_clock::now();

    uint64_t sim_time = 0;
    uint64_t pn = 0;
    uint64_t checksum = 1469598103934665603ULL;
    auto fold = [&](uint64_t v) {
        for (int i = 0; i < 8; ++i) {
            checksum ^= (v >> (8 * i)) & 0xFFULL;
            checksum *= 1099511628211ULL;
        }
    };

    for (uint64_t cyc = 0; cyc < kCycles; ++cyc) {
        uint64_t base = pn;
        bool blackhole = (cyc > 0 && cyc % 13 == 0);
        bool loss_storm = (cyc > 0 && cyc % 7 == 0 && !blackhole);
        bool multi = (cyc % 5 == 0);

        uint64_t spacing = blackhole ? 500 : 1;
        for (uint64_t i = 0; i < kCycle; ++i) {
            sim_time += spacing;
            if (!eng.send(sim_time, pn, 1200, 1)) {
                std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                return 1;
            }
            ++pn;
        }

        if (blackhole) {
            // Black hole: no ACK frame arrives, so loss detection (which
            // needs a largest-acked reference) stays idle while repeated
            // TICKs drive exponential PTO backoff. The late ACK of only the
            // largest packet then arms time-threshold loss detection, which
            // drains the burst and triggers persistent congestion.
            for (int s = 0; s < 30; ++s) {
                sim_time += 1000;
                if (!eng.tick(sim_time)) {
                    std::cout
                        << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                    return 1;
                }
            }
            // Once the path recovers the peer acknowledges the largest
            // packet promptly (a normal-sized RTT sample), which arms loss
            // detection; the following TICKs drain the aged burst across the
            // persistent-congestion threshold.
            uint64_t ack_time = sim_time + 30;
            std::vector<uint64_t> args{base + kCycle - 1, 0, 0};
            uint64_t na = 0;
            if (!eng.ack(ack_time, args, na)) {
                std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                return 1;
            }
            sim_time = ack_time;
            for (int s = 0; s < 5; ++s) {
                sim_time += 1000;
                if (!eng.tick(sim_time)) {
                    std::cout
                        << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                    return 1;
                }
            }
        } else if (loss_storm) {
            // First 10 packets of the cycle are lost; ack the rest in one
            // range, triggering packet-threshold loss detection.
            uint64_t ack_time = sim_time + 30;
            // Range [base+10, base+99]; first_range is relative to the
            // largest acked packet, hence a constant width.
            std::vector<uint64_t> args{
                base + kCycle - 1, 5, kCycle - 1 - 10};
            uint64_t na = 0;
            if (!eng.ack(ack_time, args, na)) {
                std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                return 1;
            }
            sim_time = ack_time;
        } else if (multi) {
            // Multi-segment ACK per RFC 9000 19.3.1: ack the upper half
            // then a lower portion, leaving a small gap for later cleanup.
            uint64_t ack_time = sim_time + 20 + (cyc % 3) * 7;
            std::vector<uint64_t> args;
            args.push_back(base + kCycle - 1);
            args.push_back(cyc % 2 == 0 ? 8 : 3);
            args.push_back(49); // first range: [base+50, base+99]
            args.push_back(0);  // gap: skip base+49
            args.push_back(47); // second range: [base, base+47]
            uint64_t na = 0;
            if (!eng.ack(ack_time, args, na)) {
                std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                return 1;
            }
            sim_time = ack_time;
        } else {
            uint64_t ack_time = sim_time + 15 + (cyc % 4) * 5;
            std::vector<uint64_t> args{base + kCycle - 1, 2, kCycle - 1};
            uint64_t na = 0;
            if (!eng.ack(ack_time, args, na)) {
                std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
                return 1;
            }
            sim_time = ack_time;
        }

        // Invariant: bookkeeping must match an independent recomputation,
        // and the window must never fall below its configured floor.
        if (eng.bytesInFlight() != eng.recomputeInFlightBytes() ||
            eng.cwnd() < eng.minCwnd()) {
            std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
            return 1;
        }

        if (cyc % 127 == 0) {
            fold(eng.checksumState());
        }
    }

    // Resolve every outstanding packet with one covering ACK.
    uint64_t largest = pn - 1;
    sim_time += 500;
    std::vector<uint64_t> final_args{largest, 0, largest};
    uint64_t na = 0;
    if (!eng.ack(sim_time, final_args, na)) {
        std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
        return 1;
    }
    sim_time += 5000;
    if (!eng.tick(sim_time)) {
        std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
        return 1;
    }

    if (!eng.allResolved() || eng.sentCount() != kTotal ||
        eng.bytesInFlight() != 0 || eng.cwnd() < eng.minCwnd() ||
        eng.bytesInFlight() != eng.recomputeInFlightBytes()) {
        std::cout << "{\"ok\":false,\"error\":\"SELF_CHECK\"}\n";
        return 1;
    }
    fold(eng.checksumState());

    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();

    char hex[32];
    std::snprintf(hex, sizeof(hex), "%016llx",
                  static_cast<unsigned long long>(checksum));
    char buf[512];
    std::snprintf(
        buf, sizeof(buf),
        "{\"ok\":true,\"packets\":%llu,\"acked\":%llu,\"lost\":%llu,"
        "\"congestion_events\":%llu,\"persistent_congestion_events\":%llu,"
        "\"pto_events\":%llu,\"checksum\":\"%s\",\"seconds\":%.6f,"
        "\"peak_rss_bytes\":%llu}",
        static_cast<unsigned long long>(eng.sentCount()),
        static_cast<unsigned long long>(eng.ackedCount()),
        static_cast<unsigned long long>(eng.lostCount()),
        static_cast<unsigned long long>(eng.congestionEvents()),
        static_cast<unsigned long long>(eng.persistentEvents()),
        static_cast<unsigned long long>(eng.ptoEvents()),
        hex, seconds,
        static_cast<unsigned long long>(peakRssBytes()));
    std::cout << buf << '\n';
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 3 && std::string(argv[1]) == "sim") {
        return runSim(argv[2]);
    }
    if (argc == 2 && std::string(argv[1]) == "bench") {
        return runBench();
    }
    printInvalid();
    return 1;
}
