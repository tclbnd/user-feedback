#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <sstream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

struct OpId {
    int site = -1;
    int seq = 0;
    bool operator==(const OpId& o) const { return site == o.site && seq == o.seq; }
};

inline uint64_t pack_id(const OpId& id) {
    return ((uint64_t)(uint32_t)(id.site + 1) << 32) | (uint32_t)id.seq;
}

struct Op {
    bool is_ins = true;
    OpId id{};
    OpId ref_id{};
    uint64_t lamport = 0;
    char ch = 0;
};

struct Cell {
    OpId id{};
    uint64_t lamport = 0;
    char ch = 0;
    bool deleted = false;
};

class NaiveReplica {
public:
    NaiveReplica(int id, int num_replicas)
        : id_(id), vv_(num_replicas, 0) {}

    int visible_len() const {
        int c = 0;
        for (const auto& cell : cells_) if (!cell.deleted) c++;
        return c;
    }
    int tombstone_count() const {
        int c = 0;
        for (const auto& cell : cells_) if (cell.deleted) c++;
        return c;
    }
    int pending_count() const { return 0; } // BUG: 无待决因果缓冲区
    const std::vector<int>& vv() const { return vv_; }
    const std::vector<Op>& applied_log() const { return log_; }

    std::vector<Op> local_insert(int pos, const std::string& text) {
        std::vector<Op> gen;
        OpId anchor{-1, 0};
        int vis = 0;
        for (const auto& cell : cells_) {
            if (!cell.deleted) {
                if (vis == pos - 1) { anchor = cell.id; break; }
                vis++;
            }
        }
        for (char c : text) {
            Op op;
            op.is_ins = true;
            op.id = {id_, ++local_seq_};
            op.ref_id = anchor;
            op.lamport = ++lamport_;
            op.ch = c;
            apply_naive(op);
            gen.push_back(op);
            anchor = op.id;
        }
        return gen;
    }

    std::vector<Op> local_delete(int pos, int count) {
        std::vector<Op> gen;
        int vis = 0;
        std::vector<OpId> targets;
        for (const auto& cell : cells_) {
            if (!cell.deleted) {
                if (vis >= pos && (int)targets.size() < count) targets.push_back(cell.id);
                vis++;
            }
        }
        for (const auto& tid : targets) {
            Op op;
            op.is_ins = false;
            op.id = {id_, ++local_seq_};
            op.ref_id = tid;
            op.lamport = ++lamport_;
            apply_naive(op);
            gen.push_back(op);
        }
        return gen;
    }

    void deliver(const Op& op) {
        // BUG: 不做幂等、不做因果缓冲、乱序直接丢弃或乱插
        apply_naive(op);
    }

    int compact(const std::vector<int>&) {
        // BUG: 粗暴直接清空所有墓碑，完全无视稳定版本向量前沿 H 与副本自身追齐检查
        int rec = 0;
        std::vector<Cell> kept;
        for (const auto& c : cells_) {
            if (c.deleted) rec++;
            else kept.push_back(c);
        }
        cells_.swap(kept);
        return rec;
    }

    std::string text() const {
        std::string s;
        for (const auto& c : cells_) if (!c.deleted) s.push_back(c.ch);
        return s;
    }

private:
    void apply_naive(const Op& op) {
        if (op.lamport > lamport_) lamport_ = op.lamport;
        if (op.is_ins) {
            size_t idx = 0;
            if (op.ref_id.site != -1) {
                bool found = false;
                for (size_t i = 0; i < cells_.size(); ++i) {
                    if (cells_[i].id == op.ref_id) {
                        idx = i + 1;
                        found = true;
                        break;
                    }
                }
                if (!found) return; // BUG: 缺失前置直接丢弃！
            }
            // BUG: 简单插在 anchor 紧后方，导致并发多字符输入交错且依赖到达顺序不收敛
            cells_.insert(cells_.begin() + (ptrdiff_t)idx, Cell{op.id, op.lamport, op.ch, false});
        } else {
            for (auto& c : cells_) {
                if (c.id == op.ref_id) {
                    c.deleted = true;
                    break;
                }
            }
        }
        if (op.id.seq > vv_[op.id.site]) vv_[op.id.site] = op.id.seq;
        log_.push_back(op);
    }

    int id_ = 0;
    int local_seq_ = 0;
    uint64_t lamport_ = 0;
    std::vector<Cell> cells_;
    std::vector<int> vv_;
    std::vector<Op> log_;
};

class NaiveCluster {
public:
    void init(int r) {
        replicas_.clear();
        op_pool_.clear();
        all_ops_.clear();
        num_replicas_ = r;
        for (int i = 0; i < r; ++i) replicas_.push_back(std::make_unique<NaiveReplica>(i, r));
    }
    void local_ins(int r, int pos, const std::string& t) {
        for (const auto& op : replicas_[r]->local_insert(pos, t)) {
            op_pool_[pack_id(op.id)] = op;
            all_ops_.push_back(op);
        }
    }
    void local_del(int r, int pos, int cnt) {
        for (const auto& op : replicas_[r]->local_delete(pos, cnt)) {
            op_pool_[pack_id(op.id)] = op;
            all_ops_.push_back(op);
        }
    }
    void deliver_op(int dst, int ss, int sq) {
        auto it = op_pool_.find(pack_id({ss, sq}));
        if (it != op_pool_.end()) replicas_[dst]->deliver(it->second);
    }
    void sync_shuffled(int src, int dst, uint64_t) {
        for (const auto& op : replicas_[src]->applied_log()) replicas_[dst]->deliver(op);
    }
    void sync_all(uint64_t) {
        for (int r = 0; r < num_replicas_; ++r)
            for (const auto& op : all_ops_) replicas_[r]->deliver(op);
    }
    int compact(int r, const std::vector<int>& h) { return replicas_[r]->compact(h); }
    NaiveReplica& rep(int r) { return *replicas_[r]; }
    int num_replicas() const { return num_replicas_; }
    size_t total_ops() const { return all_ops_.size(); }

private:
    int num_replicas_ = 0;
    std::vector<std::unique_ptr<NaiveReplica>> replicas_;
    std::unordered_map<uint64_t, Op> op_pool_;
    std::vector<Op> all_ops_;
};

struct BenchOp {
    int kind; // 0=LOCAL_INS, 1=LOCAL_DEL, 2=SYNC_ALL, 3=COMPACT_ALL
    int r = 0;
    int pos = 0;
    int count = 0;
    uint64_t seed = 0;
    std::string text;
};

static uint64_t splitmix64(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static uint64_t fnv1a64(const std::string& s) {
    uint64_t h = 1469598103934665603ULL;
    for (unsigned char c : s) {
        h ^= c;
        h *= 1099511628211ULL;
    }
    return h;
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return 1;
    NaiveCluster cl;
    std::string line;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;
        if (cmd == "INIT") { int r; iss >> r; cl.init(r); }
        else if (cmd == "LOCAL_INS") { int r, p; std::string t; iss >> r >> p >> t; cl.local_ins(r, p, t); }
        else if (cmd == "LOCAL_DEL") { int r, p, c; iss >> r >> p >> c; cl.local_del(r, p, c); }
        else if (cmd == "DELIVER_OP") { int d, ss, sq; iss >> d >> ss >> sq; cl.deliver_op(d, ss, sq); }
        else if (cmd == "SYNC_SHUFFLED") { int s, d; uint64_t sd; iss >> s >> d >> sd; cl.sync_shuffled(s, d, sd); }
        else if (cmd == "SYNC_ALL") { uint64_t sd; iss >> sd; cl.sync_all(sd); }
        else if (cmd == "COMPACT") {
            int r; iss >> r;
            std::vector<int> hor(cl.num_replicas(), 0);
            for (int i = 0; i < cl.num_replicas(); ++i) iss >> hor[i];
            int rec = cl.compact(r, hor);
            std::cout << "COMPACT replica=" << r << " reclaimed=" << rec
                      << " remaining_tombstones=" << cl.rep(r).tombstone_count() << "\n";
        } else if (cmd == "TEXT") {
            int r; iss >> r;
            std::string t = cl.rep(r).text();
            if (t.empty()) std::cout << "TEXT " << r << " 0\n";
            else std::cout << "TEXT " << r << " " << t.size() << " " << t << "\n";
        } else if (cmd == "STATE") {
            int r; iss >> r;
            const auto& rep = cl.rep(r);
            std::cout << "STATE " << r << " visible=" << rep.visible_len()
                      << " tombstones=" << rep.tombstone_count()
                      << " pending=" << rep.pending_count() << " vv=";
            const auto& v = rep.vv();
            for (size_t i = 0; i < v.size(); ++i) { if (i) std::cout << ","; std::cout << v[i]; }
            std::cout << "\n";
        }
    }
    return 0;
}

int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    const int R = 4;
    NaiveCluster cl;
    cl.init(R);
    uint64_t rng = 0x2026121100000265ULL;
    int64_t total_reclaimed = 0;
    for (int round = 0; round < 10; ++round) {
        for (int r = 0; r < R; ++r) {
            for (int step = 0; step < 80; ++step) {
                int vlen = cl.rep(r).visible_len();
                int pos = (vlen == 0) ? 0 : (int)(splitmix64(rng) % (vlen + 1));
                std::string chunk;
                int clen = 8 + (int)(splitmix64(rng) % 9);
                for (int k = 0; k < clen; ++k) chunk.push_back((char)('a' + ((r * 7 + step + k) % 26)));
                cl.local_ins(r, pos, chunk);
                if (step % 2 == 1) {
                    int v2 = cl.rep(r).visible_len();
                    if (v2 > 40) {
                        int dpos = (int)(splitmix64(rng) % (v2 - 20));
                        int dcnt = 10 + (int)(splitmix64(rng) % 10);
                        cl.local_del(r, dpos, dcnt);
                    }
                }
            }
        }
        cl.sync_all(1000 + round * 97ULL);
        std::vector<int> hor(R, std::numeric_limits<int>::max());
        for (int r = 0; r < R; ++r)
            for (int s = 0; s < R; ++s) hor[s] = std::min(hor[s], cl.rep(r).vv()[s]);
        if (round < 9) {
            for (int r = 0; r < R; ++r) total_reclaimed += cl.compact(r, hor);
        }
    }
    std::string t0_str = cl.rep(0).text();
    int conv = 1;
    for (int r = 1; r < R; ++r) if (cl.rep(r).text() != t0_str) { conv = 0; break; }
    auto t1 = std::chrono::steady_clock::now();
    double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    std::cout << std::fixed << std::setprecision(2)
              << "BENCH ops=" << cl.total_ops()
              << " visible=" << t0_str.size()
              << " tombstones=" << cl.rep(0).tombstone_count()
              << " reclaimed=" << total_reclaimed
              << " hash=" << fnv1a64(t0_str)
              << " converged=" << conv
              << " elapsed_ms=" << ms << "\n";
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    if (argc >= 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    if (argc >= 2 && std::string(argv[1]) == "bench") return run_bench();
    return 2;
}
