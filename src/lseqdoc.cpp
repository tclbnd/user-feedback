#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

struct OpId {
    int site = -1;
    int seq = 0;
    bool operator==(const OpId& o) const { return site == o.site && seq == o.seq; }
};

inline uint64_t pack_id(const OpId& id) {
    return (static_cast<uint64_t>(static_cast<uint32_t>(id.site + 1)) << 32) |
           static_cast<uint32_t>(id.seq);
}

struct Op {
    bool is_ins = true;
    OpId id{};
    OpId ref_id{};
    uint64_t lamport = 0;
    char ch = 0;
};

static uint64_t splitmix64(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static uint32_t treap_priority(uint64_t key) {
    uint64_t z = key + 0x9e3779b97f4a7c15ULL;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return static_cast<uint32_t>(z ^ (z >> 31));
}

struct DelRef {
    int site;
    int seq;
    int next;
};

struct GraphNode {
    uint64_t key = 0;
    uint64_t lamport = 0;
    int site = 0;
    int seq = 0;
    int depth = 0;
    std::array<int, 21> up{};
};

// Immutable causal forest.  The canonical text is its pre-order traversal,
// with every set of siblings ordered by descending (lamport, site).
class Graph {
public:
    static constexpr int LOG = 21;

    Graph() { reset(); }

    void reset() {
        nodes_.clear();
        index_.clear();
        GraphNode root;
        root.key = 0;
        root.depth = 0;
        root.up.fill(-1);
        nodes_.push_back(root);
        index_.emplace(0, 0);
    }

    int add_insert(const Op& op) {
        const uint64_t key = pack_id(op.id);
        if (auto it = index_.find(key); it != index_.end()) return it->second;

        int parent = 0;
        if (op.ref_id.site >= 0) parent = index_.at(pack_id(op.ref_id));

        GraphNode node;
        node.key = key;
        node.lamport = op.lamport;
        node.site = op.id.site;
        node.seq = op.id.seq;
        node.depth = nodes_[parent].depth + 1;
        node.up.fill(-1);
        node.up[0] = parent;
        for (int k = 1; k < LOG; ++k) {
            const int middle = node.up[k - 1];
            node.up[k] = (middle < 0 ? -1 : nodes_[middle].up[k - 1]);
        }

        const int gid = static_cast<int>(nodes_.size());
        nodes_.push_back(node);
        index_.emplace(key, gid);
        return gid;
    }

    int index_of(uint64_t key) const {
        auto it = index_.find(key);
        return it == index_.end() ? -1 : it->second;
    }

    // Returns -1 when a precedes b, 1 when b precedes a, and 0 only for equal.
    int compare(int a, int b) const {
        if (a == b) return 0;
        int x = a;
        int y = b;

        if (nodes_[x].depth > nodes_[y].depth) {
            const int lifted = lift(x, nodes_[x].depth - nodes_[y].depth);
            if (lifted == y) return 1;  // y is an ancestor of x, so y precedes x.
            x = lifted;
        } else if (nodes_[y].depth > nodes_[x].depth) {
            const int lifted = lift(y, nodes_[y].depth - nodes_[x].depth);
            if (lifted == x) return -1; // x is an ancestor of y, so x precedes y.
            y = lifted;
        }

        for (int k = LOG - 1; k >= 0; --k) {
            const int ux = nodes_[x].up[k];
            const int uy = nodes_[y].up[k];
            if (ux != uy) {
                x = ux;
                y = uy;
            }
        }

        // x and y are now the distinct children of their lowest common ancestor.
        const GraphNode& cx = nodes_[x];
        const GraphNode& cy = nodes_[y];
        if (cx.lamport != cy.lamport) return cx.lamport > cy.lamport ? -1 : 1;
        if (cx.site != cy.site) return cx.site > cy.site ? -1 : 1;
        if (cx.seq != cy.seq) return cx.seq < cy.seq ? -1 : 1;
        return cx.key < cy.key ? -1 : 1;
    }

private:
    int lift(int x, int distance) const {
        for (int k = 0; k < LOG; ++k) {
            if ((distance >> k) & 1) x = nodes_[x].up[k];
        }
        return x;
    }

    std::vector<GraphNode> nodes_;
    std::unordered_map<uint64_t, int> index_;
};

struct TNode {
    uint64_t id = 0;
    int gid = -1;
    int left = -1;
    int right = -1;
    uint32_t priority = 0;
    int size = 1;
    int visible = 1;
    char ch = 0;
    int site = 0;
    int seq = 0;
    int delete_head = -1;
    bool deleted = false;
    bool erased = false;
};

class Replica {
public:
    Replica(int id, int replica_count)
        : id_(id), replica_count_(replica_count), vv_(replica_count, 0) {}

    int visible_len() const { return visible_of(root_); }
    int tombstone_count() const { return tombstone_count_; }
    int pending_count() const { return static_cast<int>(pending_.size()); }
    const std::vector<int>& vv() const { return vv_; }
    const std::vector<uint64_t>& applied_keys() const { return applied_order_; }

    std::vector<Op> local_insert(int pos, const std::string& text, Graph& graph) {
        std::vector<Op> produced;
        OpId anchor{-1, 0};
        if (pos > 0) anchor = node_id(kth_visible_node(root_, pos - 1));

        for (char c : text) {
            Op op;
            op.is_ins = true;
            op.id = {id_, ++local_seq_};
            op.ref_id = anchor;
            op.lamport = ++lamport_;
            op.ch = c;
            produced.push_back(op);
            ingest(op, graph);
            anchor = op.id;
        }
        return produced;
    }

    std::vector<Op> local_delete(int pos, int count, Graph& graph) {
        std::vector<OpId> targets;
        targets.reserve(count);
        for (int i = 0; i < count; ++i) {
            const int node = kth_visible_node(root_, pos + i);
            if (node < 0) break;
            targets.push_back(node_id(node));
        }

        std::vector<Op> produced;
        produced.reserve(targets.size());
        for (const OpId& target : targets) {
            Op op;
            op.is_ins = false;
            op.id = {id_, ++local_seq_};
            op.ref_id = target;
            op.lamport = ++lamport_;
            produced.push_back(op);
            ingest(op, graph);
        }
        return produced;
    }

    void ingest(const Op& op, Graph& graph) {
        const uint64_t key = pack_id(op.id);
        if (applied_.count(key) != 0 || pending_.count(key) != 0) return;

        // A received Lamport timestamp advances the local clock even while the
        // operation is waiting for a causal dependency.
        lamport_ = std::max(lamport_, op.lamport);

        if (!dependency_ready(op)) {
            pending_.emplace(key, op);
            waiters_[pack_id(op.ref_id)].push_back(key);
            return;
        }

        std::vector<Op> wake_stack;
        wake_stack.push_back(op);
        while (!wake_stack.empty()) {
            Op current = std::move(wake_stack.back());
            wake_stack.pop_back();
            const uint64_t current_key = pack_id(current.id);
            if (applied_.count(current_key) != 0) continue;

            lamport_ = std::max(lamport_, current.lamport);
            if (current.is_ins) apply_insert(current, graph);
            else apply_delete(current, graph);

            applied_.insert(current_key);
            applied_order_.push_back(current_key);
            advance_version_vector(current.id);

            auto wait_it = waiters_.find(current_key);
            if (wait_it == waiters_.end()) continue;
            std::vector<uint64_t> waiting = std::move(wait_it->second);
            waiters_.erase(wait_it);

            for (uint64_t waiter_key : waiting) {
                auto pending_it = pending_.find(waiter_key);
                if (pending_it == pending_.end()) continue;
                Op dependent = std::move(pending_it->second);
                pending_.erase(pending_it);
                wake_stack.push_back(std::move(dependent));
            }
        }
    }

    int compact(const std::vector<int>& horizon, Graph& graph) {
        if (static_cast<int>(horizon.size()) != replica_count_) return 0;
        for (int site = 0; site < replica_count_; ++site) {
            if (vv_[site] < horizon[site]) return 0;
        }

        std::unordered_set<uint64_t> referenced;
        referenced.reserve(pending_.size() * 2 + 1);
        for (const auto& entry : pending_) {
            referenced.insert(pack_id(entry.second.ref_id));
        }

        int reclaimed = 0;
        for (int i = 0; i < static_cast<int>(nodes_.size()); ++i) {
            TNode& node = nodes_[i];
            if (node.erased || !node.deleted) continue;
            if (referenced.count(node.id) != 0) continue;
            if (node.seq > horizon[node.site]) continue;

            bool deletion_stable = false;
            for (int record = node.delete_head; record >= 0;
                 record = deletion_records_[record].next) {
                const DelRef& ref = deletion_records_[record];
                if (ref.site >= 0 && ref.site < replica_count_ &&
                    ref.seq <= horizon[ref.site]) {
                    deletion_stable = true;
                    break;
                }
            }
            if (!deletion_stable) continue;

            root_ = erase_by_gid(root_, node.gid, graph);
            node.erased = true;
            --tombstone_count_;
            ++reclaimed;
        }
        return reclaimed;
    }

    std::string text() const {
        std::string result;
        result.reserve(visible_len());
        collect_text(root_, result);
        return result;
    }

private:
    int visible_of(int node) const { return node < 0 ? 0 : nodes_[node].visible; }
    int size_of(int node) const { return node < 0 ? 0 : nodes_[node].size; }

    void pull(int node) {
        nodes_[node].size = 1 + size_of(nodes_[node].left) +
                           size_of(nodes_[node].right);
        nodes_[node].visible =
            (nodes_[node].deleted ? 0 : 1) +
            visible_of(nodes_[node].left) +
            visible_of(nodes_[node].right);
    }

    OpId node_id(int node) const {
        if (node < 0) return {-1, 0};
        return {nodes_[node].site, nodes_[node].seq};
    }

    int kth_visible_node(int root, int k) const {
        while (root >= 0) {
            const int left_visible = visible_of(nodes_[root].left);
            if (k < left_visible) {
                root = nodes_[root].left;
                continue;
            }
            k -= left_visible;
            if (!nodes_[root].deleted) {
                if (k == 0) return root;
                --k;
            }
            root = nodes_[root].right;
        }
        return -1;
    }

    void split_by_gid(int root, int gid, int& left, int& right,
                      const Graph& graph) {
        if (root < 0) {
            left = right = -1;
            return;
        }
        if (graph.compare(gid, nodes_[root].gid) < 0) {
            split_by_gid(nodes_[root].left, gid, left, nodes_[root].left, graph);
            right = root;
            pull(right);
        } else {
            split_by_gid(nodes_[root].right, gid, nodes_[root].right, right, graph);
            left = root;
            pull(left);
        }
    }

    int insert_node(int root, int new_node, const Graph& graph) {
        if (root < 0) return new_node;
        if (nodes_[new_node].priority > nodes_[root].priority) {
            split_by_gid(root, nodes_[new_node].gid,
                         nodes_[new_node].left, nodes_[new_node].right, graph);
            pull(new_node);
            return new_node;
        }
        if (graph.compare(nodes_[new_node].gid, nodes_[root].gid) < 0) {
            nodes_[root].left =
                insert_node(nodes_[root].left, new_node, graph);
        } else {
            nodes_[root].right =
                insert_node(nodes_[root].right, new_node, graph);
        }
        pull(root);
        return root;
    }

    void apply_insert(const Op& op, Graph& graph) {
        const int gid = graph.add_insert(op);
        TNode node;
        node.id = pack_id(op.id);
        node.gid = gid;
        node.priority = treap_priority(node.id);
        node.ch = op.ch;
        node.site = op.id.site;
        node.seq = op.id.seq;
        const int index = static_cast<int>(nodes_.size());
        nodes_.push_back(node);
        root_ = insert_node(root_, index, graph);
    }

    void record_delete(int root, int target_gid, const DelRef& record,
                       const Graph& graph) {
        if (root < 0) return;
        if (nodes_[root].gid == target_gid) {
            if (!nodes_[root].deleted) {
                nodes_[root].deleted = true;
                ++tombstone_count_;
            }
            DelRef stored = record;
            stored.next = nodes_[root].delete_head;
            deletion_records_.push_back(stored);
            nodes_[root].delete_head =
                static_cast<int>(deletion_records_.size()) - 1;
            pull(root);
            return;
        }
        if (graph.compare(target_gid, nodes_[root].gid) < 0) {
            record_delete(nodes_[root].left, target_gid, record, graph);
        } else {
            record_delete(nodes_[root].right, target_gid, record, graph);
        }
        pull(root);
    }

    void apply_delete(const Op& op, Graph& graph) {
        const int target_gid = graph.index_of(pack_id(op.ref_id));
        if (target_gid >= 0) {
            record_delete(root_, target_gid,
                          {op.id.site, op.id.seq, -1}, graph);
        }
    }

    int merge_treaps(int left, int right, const Graph& graph) {
        if (left < 0) return right;
        if (right < 0) return left;
        if (nodes_[left].priority > nodes_[right].priority) {
            nodes_[left].right =
                merge_treaps(nodes_[left].right, right, graph);
            pull(left);
            return left;
        }
        nodes_[right].left =
            merge_treaps(left, nodes_[right].left, graph);
        pull(right);
        return right;
    }

    int erase_by_gid(int root, int gid, const Graph& graph) {
        if (root < 0) return -1;
        if (nodes_[root].gid == gid) {
            return merge_treaps(nodes_[root].left, nodes_[root].right, graph);
        }
        if (graph.compare(gid, nodes_[root].gid) < 0) {
            nodes_[root].left =
                erase_by_gid(nodes_[root].left, gid, graph);
        } else {
            nodes_[root].right =
                erase_by_gid(nodes_[root].right, gid, graph);
        }
        pull(root);
        return root;
    }

    void collect_text(int root, std::string& output) const {
        if (root < 0) return;
        collect_text(nodes_[root].left, output);
        if (!nodes_[root].deleted) output.push_back(nodes_[root].ch);
        collect_text(nodes_[root].right, output);
    }

    bool dependency_ready(const Op& op) const {
        if (op.is_ins && op.ref_id.site < 0) return true;
        return applied_.count(pack_id(op.ref_id)) != 0;
    }

    void advance_version_vector(const OpId& id) {
        if (id.site < 0 || id.site >= replica_count_) return;
        if (id.seq != vv_[id.site] + 1) return;
        ++vv_[id.site];
        while (applied_.count(pack_id({id.site, vv_[id.site] + 1})) != 0) {
            ++vv_[id.site];
        }
    }

    int id_;
    int replica_count_;
    int local_seq_ = 0;
    uint64_t lamport_ = 0;
    std::vector<int> vv_;

    int root_ = -1;
    int tombstone_count_ = 0;
    std::vector<TNode> nodes_;
    std::vector<DelRef> deletion_records_;

    std::unordered_set<uint64_t> applied_;
    std::vector<uint64_t> applied_order_;
    std::unordered_map<uint64_t, Op> pending_;
    std::unordered_map<uint64_t, std::vector<uint64_t>> waiters_;
};

class Cluster {
public:
    void init(int replica_count) {
        replica_count_ = replica_count;
        graph_.reset();
        op_pool_.clear();
        all_ops_.clear();
        replicas_.clear();
        replicas_.reserve(replica_count);
        for (int i = 0; i < replica_count; ++i) {
            replicas_.emplace_back(i, replica_count);
        }
    }

    void local_ins(int replica, int pos, const std::string& text) {
        std::vector<Op> ops = replicas_[replica].local_insert(pos, text, graph_);
        for (const Op& op : ops) {
            op_pool_.emplace(pack_id(op.id), op);
            all_ops_.push_back(op);
        }
    }

    void local_del(int replica, int pos, int count) {
        std::vector<Op> ops = replicas_[replica].local_delete(pos, count, graph_);
        for (const Op& op : ops) {
            op_pool_.emplace(pack_id(op.id), op);
            all_ops_.push_back(op);
        }
    }

    void deliver_op(int dst, int src_site, int src_seq) {
        deliver_key(dst, pack_id({src_site, src_seq}));
    }

    void sync_shuffled(int src, int dst, uint64_t seed) {
        std::vector<uint64_t> packets = replicas_[src].applied_keys();
        if (packets.empty()) return;

        uint64_t rng = seed ^ 0xd1b54a32d192ed03ULL;
        const size_t duplicate_count = packets.size() / 8;
        for (size_t i = 0; i < duplicate_count; ++i) {
            packets.push_back(packets[static_cast<size_t>(splitmix64(rng) % packets.size())]);
        }
        shuffle_keys(packets, seed ^ 0x9e3779b97f4a7c15ULL);
        for (uint64_t key : packets) deliver_key(dst, key);
    }

    void sync_all(uint64_t seed) {
        std::vector<uint64_t> keys;
        keys.reserve(all_ops_.size());
        for (const Op& op : all_ops_) keys.push_back(pack_id(op.id));
        shuffle_keys(keys, seed);
        for (int replica = 0; replica < replica_count_; ++replica) {
            for (uint64_t key : keys) deliver_key(replica, key);
        }
    }

    int compact(int replica, const std::vector<int>& horizon) {
        return replicas_[replica].compact(horizon, graph_);
    }

    Replica& rep(int replica) { return replicas_[replica]; }
    int num_replicas() const { return replica_count_; }
    size_t total_ops() const { return all_ops_.size(); }

private:
    void deliver_key(int dst, uint64_t key) {
        auto it = op_pool_.find(key);
        if (it != op_pool_.end()) replicas_[dst].ingest(it->second, graph_);
    }

    static void shuffle_keys(std::vector<uint64_t>& keys, uint64_t seed) {
        uint64_t state = seed == 0 ? 0x243f6a8885a308d3ULL : seed;
        for (size_t i = keys.size(); i > 1; --i) {
            const size_t j = static_cast<size_t>(splitmix64(state) % i);
            std::swap(keys[i - 1], keys[j]);
        }
    }

    int replica_count_ = 0;
    Graph graph_;
    std::vector<Replica> replicas_;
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
    Cluster cl;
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
    Cluster cl;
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
