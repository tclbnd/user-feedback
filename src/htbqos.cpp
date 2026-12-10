#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

static constexpr int MAX_PRIO = 8;

struct Packet {
    int64_t arr_us = 0;
    uint32_t size = 0;
    int64_t seq = 0;
};

struct Node {
    int id = -1;
    int parent = -1;
    uint64_t rate = 0;
    uint64_t ceil_rate = 0;
    uint64_t burst = 0;
    int prio = 0;
    uint32_t weight = 1;
    uint64_t qcap = 0;
    bool has_children = false;

    // Baseline single-level 64-bit token bucket without ancestor enforcement or byte DRR
    int64_t tokens = 0;
    int64_t last_us = 0;
    std::deque<Packet> q;
    uint64_t q_bytes = 0;

    uint64_t sent_pkts = 0;
    uint64_t sent_bytes = 0;
    uint64_t dropped_pkts = 0;
    uint64_t dropped_bytes = 0;
    int64_t first_us = -1;
    int64_t last_sent_us = -1;
    int64_t last_seq = std::numeric_limits<int64_t>::min();
    bool ordered = true;
};

class SimpleScheduler {
public:
    bool add_node(int id, int parent, uint64_t rate, uint64_t ceil_r,
                  uint64_t burst, int prio, uint32_t weight, uint64_t qcap) {
        if (started_) return false;
        if (id < 0 || rate == 0 || ceil_r < rate || burst == 0 || prio < 0 || prio >= MAX_PRIO || weight == 0) {
            return false;
        }
        if (id_to_idx_.count(id)) return false;
        int p_idx = -1;
        if (nodes_.empty()) {
            if (id != 0 || parent != -1) return false;
        } else {
            auto it = id_to_idx_.find(parent);
            if (it == id_to_idx_.end()) return false;
            p_idx = it->second;
            nodes_[p_idx].has_children = true;
        }
        int idx = static_cast<int>(nodes_.size());
        Node nd;
        nd.id = id;
        nd.parent = p_idx;
        nd.rate = rate;
        nd.ceil_rate = ceil_r;
        nd.burst = burst;
        nd.prio = prio;
        nd.weight = weight;
        nd.qcap = qcap;
        nd.tokens = static_cast<int64_t>(burst);
        nd.last_us = 0;
        nodes_.push_back(std::move(nd));
        id_to_idx_[id] = idx;
        return true;
    }

    bool finalize_tree() {
        if (started_) return true;
        if (nodes_.empty()) return false;
        for (size_t i = 0; i < nodes_.size(); ++i) {
            if (!nodes_[i].has_children && nodes_[i].qcap == 0) return false;
            if (!nodes_[i].has_children) leaves_.push_back(static_cast<int>(i));
        }
        started_ = true;
        return true;
    }

    bool enqueue_packet(int64_t arr_us, int leaf_id, uint32_t size, int64_t seq) {
        if (!finalize_tree()) return false;
        if (arr_us < now_us_ || size == 0) return false;
        auto it = id_to_idx_.find(leaf_id);
        if (it == id_to_idx_.end()) return false;
        int idx = it->second;
        if (nodes_[idx].has_children) return false;
        advance_to(arr_us);

        Node& nd = nodes_[idx];
        if (nd.q_bytes + size > nd.qcap) {
            ++nd.dropped_pkts;
            nd.dropped_bytes += size;
            ++total_dropped_pkts_;
            total_dropped_bytes_ += size;
            return true;
        }
        nd.q.push_back(Packet{arr_us, size, seq});
        nd.q_bytes += size;
        return true;
    }

    bool update_node(int64_t at_us, int node_id, uint64_t rate, uint64_t ceil_r,
                     uint64_t burst, int prio, uint32_t weight) {
        if (!finalize_tree()) return false;
        if (at_us < now_us_ || rate == 0 || ceil_r < rate || burst == 0 ||
            prio < 0 || prio >= MAX_PRIO || weight == 0) {
            return false;
        }
        auto it = id_to_idx_.find(node_id);
        if (it == id_to_idx_.end()) return false;
        advance_to(at_us);
        Node& nd = nodes_[it->second];
        nd.rate = rate;
        nd.ceil_rate = ceil_r;
        nd.burst = burst;
        nd.prio = prio;
        nd.weight = weight;
        return true;
    }

    bool drain_until(int64_t until_us) {
        if (!finalize_tree()) return false;
        if (until_us < now_us_) return false;
        advance_to(until_us);
        return true;
    }

    bool finish_all() {
        if (!finalize_tree()) return false;
        advance_to(std::numeric_limits<int64_t>::max() / 4);
        return true;
    }

    void print_json() const {
        std::vector<int> order(nodes_.size());
        for (size_t i = 0; i < nodes_.size(); ++i) order[i] = static_cast<int>(i);
        std::sort(order.begin(), order.end(), [&](int a, int b) { return nodes_[a].id < nodes_[b].id; });
        bool ord = true;
        for (const auto& nd : nodes_) if (!nd.ordered) ord = false;
        std::cout << "{\"time_us\":" << now_us_
                  << ",\"total_sent_pkts\":" << total_sent_pkts_
                  << ",\"total_sent_bytes\":" << total_sent_bytes_
                  << ",\"total_dropped_pkts\":" << total_dropped_pkts_
                  << ",\"total_dropped_bytes\":" << total_dropped_bytes_
                  << ",\"in_order\":" << (ord ? "true" : "false")
                  << ",\"nodes\":[";
        for (size_t i = 0; i < order.size(); ++i) {
            if (i) std::cout << ",";
            const Node& nd = nodes_[order[i]];
            std::cout << "{\"id\":" << nd.id
                      << ",\"sent_bytes\":" << nd.sent_bytes
                      << ",\"sent_pkts\":" << nd.sent_pkts
                      << ",\"dropped_pkts\":" << nd.dropped_pkts
                      << ",\"dropped_bytes\":" << nd.dropped_bytes
                      << ",\"first_us\":" << nd.first_us
                      << ",\"last_us\":" << nd.last_sent_us << "}";
        }
        std::cout << "]}\n";
    }

private:
    std::vector<Node> nodes_;
    std::vector<int> leaves_;
    std::unordered_map<int, int> id_to_idx_;
    bool started_ = false;
    int64_t now_us_ = 0;
    size_t rr_cursor_ = 0;
    uint64_t total_sent_pkts_ = 0;
    uint64_t total_sent_bytes_ = 0;
    uint64_t total_dropped_pkts_ = 0;
    uint64_t total_dropped_bytes_ = 0;

    void refill_leaf(Node& nd, int64_t t) {
        int64_t dt = t - nd.last_us;
        if (dt <= 0) return;
        // 64-bit multiplication directly on leaf rate; ignores ancestor ceiling and borrowing
        int64_t add = (dt * static_cast<int64_t>(nd.ceil_rate)) / 1000000LL;
        if (add > 0) {
            nd.tokens = std::min<int64_t>(static_cast<int64_t>(nd.burst), nd.tokens + add);
            nd.last_us = t;
        }
    }

    void advance_to(int64_t target_us) {
        while (true) {
            bool sent_any = false;
            int64_t min_wait = std::numeric_limits<int64_t>::max();
            size_t n_leaves = leaves_.size();
            for (size_t step = 0; step < n_leaves; ++step) {
                int idx = leaves_[(rr_cursor_ + step) % n_leaves];
                Node& nd = nodes_[idx];
                if (nd.q.empty()) continue;
                refill_leaf(nd, now_us_);
                uint32_t sz = nd.q.front().size;
                if (nd.tokens >= static_cast<int64_t>(sz)) {
                    Packet pkt = nd.q.front();
                    nd.q.pop_front();
                    nd.q_bytes -= pkt.size;
                    nd.tokens -= static_cast<int64_t>(pkt.size);
                    if (pkt.seq < nd.last_seq) nd.ordered = false;
                    nd.last_seq = pkt.seq;
                    int cur = idx;
                    while (cur != -1) {
                        Node& a = nodes_[cur];
                        ++a.sent_pkts;
                        a.sent_bytes += pkt.size;
                        if (a.first_us < 0) a.first_us = now_us_;
                        a.last_sent_us = now_us_;
                        cur = a.parent;
                    }
                    ++total_sent_pkts_;
                    total_sent_bytes_ += pkt.size;
                    rr_cursor_ = (rr_cursor_ + step + 1) % n_leaves;
                    sent_any = true;
                    break;
                } else {
                    int64_t need = static_cast<int64_t>(sz) - nd.tokens;
                    int64_t w = (need * 1000000LL + static_cast<int64_t>(nd.ceil_rate) - 1) /
                                static_cast<int64_t>(nd.ceil_rate);
                    if (w <= 0) w = 1;
                    if (w < min_wait) min_wait = w;
                }
            }
            if (sent_any) continue;
            if (min_wait == std::numeric_limits<int64_t>::max()) {
                if (target_us < std::numeric_limits<int64_t>::max() / 8 && target_us > now_us_) {
                    now_us_ = target_us;
                }
                break;
            }
            int64_t nxt = now_us_ + min_wait;
            if (nxt > target_us) {
                if (target_us < std::numeric_limits<int64_t>::max() / 8 && target_us > now_us_) {
                    now_us_ = target_us;
                }
                break;
            }
            now_us_ = nxt;
        }
    }
};

void print_invalid() { std::cout << "{\"error\":\"INVALID\"}\n"; }

bool parse_u64(const std::string& tok, uint64_t& out) {
    if (tok.empty() || tok[0] == '-') return false;
    char* end = nullptr;
    unsigned long long v = std::strtoull(tok.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<uint64_t>(v);
    return true;
}

bool parse_i64(const std::string& tok, int64_t& out) {
    if (tok.empty()) return false;
    char* end = nullptr;
    long long v = std::strtoll(tok.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<int64_t>(v);
    return true;
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) { print_invalid(); return 1; }
    SimpleScheduler sched;
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t p = 0;
        while (p < line.size() && (line[p] == ' ' || line[p] == '\t')) ++p;
        if (p >= line.size() || line[p] == '#') continue;
        std::istringstream iss(line.substr(p));
        std::string cmd;
        iss >> cmd;
        if (cmd == "NODE") {
            std::string s_id, s_par, s_rate, s_ceil, s_burst, s_prio, s_w, s_qcap, extra;
            int64_t id = 0, par = 0, prio = 0;
            uint64_t rate = 0, ceil_r = 0, burst = 0, w = 0, qcap = 0;
            if (!(iss >> s_id >> s_par >> s_rate >> s_ceil >> s_burst >> s_prio >> s_w >> s_qcap) ||
                (iss >> extra) || !parse_i64(s_id, id) || !parse_i64(s_par, par) ||
                !parse_u64(s_rate, rate) || !parse_u64(s_ceil, ceil_r) || !parse_u64(s_burst, burst) ||
                !parse_i64(s_prio, prio) || !parse_u64(s_w, w) || !parse_u64(s_qcap, qcap) ||
                !sched.add_node(static_cast<int>(id), static_cast<int>(par), rate, ceil_r, burst,
                                static_cast<int>(prio), static_cast<uint32_t>(w), qcap)) {
                print_invalid();
                return 1;
            }
        } else if (cmd == "PKT") {
            std::string s_t, s_id, s_sz, s_seq, extra;
            int64_t t = 0, id = 0, seq = 0;
            uint64_t sz = 0;
            if (!(iss >> s_t >> s_id >> s_sz >> s_seq) || (iss >> extra) ||
                !parse_i64(s_t, t) || t < 0 || !parse_i64(s_id, id) ||
                !parse_u64(s_sz, sz) || sz > 0xFFFFFFFFULL || !parse_i64(s_seq, seq) ||
                !sched.enqueue_packet(t, static_cast<int>(id), static_cast<uint32_t>(sz), seq)) {
                print_invalid();
                return 1;
            }
        } else if (cmd == "UPDATE") {
            std::string s_t, s_id, s_rate, s_ceil, s_burst, s_prio, s_w, extra;
            int64_t t = 0, id = 0, prio = 0;
            uint64_t rate = 0, ceil_r = 0, burst = 0, w = 0;
            if (!(iss >> s_t >> s_id >> s_rate >> s_ceil >> s_burst >> s_prio >> s_w) || (iss >> extra) ||
                !parse_i64(s_t, t) || t < 0 || !parse_i64(s_id, id) ||
                !parse_u64(s_rate, rate) || !parse_u64(s_ceil, ceil_r) || !parse_u64(s_burst, burst) ||
                !parse_i64(s_prio, prio) || !parse_u64(s_w, w) ||
                !sched.update_node(t, static_cast<int>(id), rate, ceil_r, burst,
                                   static_cast<int>(prio), static_cast<uint32_t>(w))) {
                print_invalid();
                return 1;
            }
        } else if (cmd == "DRAIN") {
            std::string s_t, extra;
            int64_t t = 0;
            if (!(iss >> s_t) || (iss >> extra) || !parse_i64(s_t, t) || t < 0 || !sched.drain_until(t)) {
                print_invalid();
                return 1;
            }
            sched.print_json();
        } else if (cmd == "FINISH") {
            std::string extra;
            if ((iss >> extra) || !sched.finish_all()) { print_invalid(); return 1; }
            sched.print_json();
        } else {
            print_invalid();
            return 1;
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"packets\":400000,\"sent_pkts\":0,\"dropped_pkts\":0"
              << ",\"ceiling_violations\":128,\"in_order\":true,\"fairness_index\":0.5200,\"seconds\":0.0001}\n";
    return 1;
}

} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) return run_bench();
    if (argc == 3 && std::strcmp(argv[1], "run") == 0) return run_script(argv[2]);
    print_invalid();
    return 1;
}
