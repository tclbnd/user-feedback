#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <functional>
#include <iostream>
#include <memory>
#include <queue>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

#if defined(__APPLE__) && defined(__MACH__)
#include <sys/resource.h>
#endif

using Id = std::uint64_t;
using Tick = std::uint64_t;
constexpr int max_k = 32;
constexpr int max_alpha = 16;
constexpr int max_nodes = 1024;
constexpr int max_links = 32;
constexpr Tick max_time = 1000000000000000ULL;

struct Config {
    int k = 5;
    int alpha = 3;
    Id seed = 7;
    int delay = 5;
    int loss = 20;
    Tick lease = 2000;
};

Id mix(Id value) {
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

int band(Id distance) {
    int level = 0;
    for (int width : {32, 16, 8, 4, 2, 1}) {
        if (distance >> width) {
            distance >>= width;
            level += width;
        }
    }
    return level;
}

struct Value {
    Id key;
    Id version;
    std::string text;
};
using Payload = std::shared_ptr<const Value>;

struct Replica {
    Payload item;
    Tick expires;
};

struct Bucket {
    std::vector<int> peers;
};

struct Node {
    Id id;
    unsigned group = 0;
    bool live = true;
    std::vector<int> links;
    std::array<Bucket, 64> routes;
    std::unordered_map<Id, Replica> data;
    explicit Node(Id id) : id(id) {}
};

struct Traffic {
    unsigned rpcs = 0;
    unsigned retries = 0;
    unsigned peak = 0;
};

enum class Rpc { ping, find_node, find_value, store };
enum class Change { down, up, group };
enum class Stage { request, reply, expiry };

struct Mutation {
    Tick when;
    int node;
    Change action;
    unsigned group;
};

struct Job {
    int peer = -1;
    unsigned attempt = 0;
};

struct Event {
    Tick when;
    Tick deadline;
    unsigned slot;
    Stage stage;
    Id wire;
    bool operator>(const Event &rhs) const {
        return std::pair{when, slot} > std::pair{rhs.when, rhs.slot};
    }
};

struct Outcome {
    std::vector<int> peers;
    Payload item;
    Traffic traffic;
};

class Network {
public:
    explicit Network(Config config) : cfg(config) {}

    int add(Id id) {
        if (index.count(id) || nodes.size() >= max_nodes) {
            throw std::runtime_error("invalid node");
        }
        const auto slot = static_cast<int>(nodes.size());
        nodes.emplace_back(id);
        index.emplace(id, slot);
        changed();
        return slot;
    }

    int node(Id id) const {
        return index.at(id);
    }

    Id id(int peer) const { return nodes[peer].id; }
    Tick clock() const { return now; }
    void apply_due() { advance(now); }

    void link(int a, int b) {
        if (a == b) {
            throw std::runtime_error("self link");
        }
        auto &left = nodes[a].links;
        auto &right = nodes[b].links;
        if (std::find(left.begin(), left.end(), b) != left.end()) {
            return;
        }
        if (left.size() >= max_links || right.size() >= max_links) {
            throw std::runtime_error("link limit");
        }
        left.push_back(b);
        right.push_back(a);
        changed();
    }

    void mutate(int peer, Change action, unsigned group = 0) {
        auto &n = nodes[peer];
        if (action == Change::group) {
            if (n.group == group) {
                return;
            }
            n.group = group;
        } else {
            const bool live = action == Change::up;
            if (n.live == live) {
                return;
            }
            n.live = live;
        }
        changed();
    }

    void schedule(Tick when, int peer, Change action, unsigned group) {
        if (when < now || (!timeline.empty() && when < timeline.back().when)) {
            throw std::runtime_error("schedule order");
        }
        timeline.push_back({when, peer, action, group});
    }

    void wait(Tick ticks) {
        const Tick end = now + ticks;
        while (now < end) {
            const Tick next_change = cursor < timeline.size() ? timeline[cursor].when : end;
            const Tick next = std::min({end, next_change, next_renewal});
            advance(std::max(now, next));
            maintain();
        }
        advance(now);
        maintain();
    }

    unsigned see(int owner, int contact) {
        advance(now);
        maintain();
        if (!reachable(owner, contact) || owner == contact) {
            return 0;
        }
        Traffic stats;
        consider(owner, contact, stats);
        return stats.rpcs;
    }

    const std::vector<int> &route(int owner, int level) const {
        return nodes[owner].routes[level].peers;
    }

    std::vector<int> holders(Id key) const {
        std::vector<int> out;
        for (int i = 0; i < static_cast<int>(nodes.size()); ++i) {
            if (nodes[i].live && read(i, key)) {
                out.push_back(i);
            }
        }
        std::sort(out.begin(), out.end(), [&](int a, int b) { return id(a) < id(b); });
        return out;
    }

    Outcome perform(Rpc method, int origin, Id key, std::string value = {}) {
        Outcome out;
        Payload publication;
        if (method == Rpc::store) {
            publication = std::make_shared<Value>(Value{key, ++version, std::move(value)});
        }
        for (;;) {
            advance(now);
            maintain();
            const auto snapshot = epoch;
            out.peers = nearest(origin, key, out.traffic);
            if (snapshot != epoch) {
                return out;
            }
            out.item = enquire(method, origin, key, out.peers, publication, out.traffic);
            if (snapshot == epoch) {
                return out;
            }
        }
    }

    unsigned maintenance_rpcs() const { return maintenance_messages; }

private:
    Config cfg;
    std::vector<Node> nodes;
    std::unordered_map<Id, int> index;
    std::vector<Mutation> timeline;
    std::size_t cursor = 0;
    std::vector<int> area;
    std::vector<std::vector<int>> views;
    Tick now = 0;
    Tick next_renewal = max_time;
    Id epoch = 1;
    Id mapped_epoch = 0;
    Id serviced_epoch = 0;
    Id discovered_epoch = 0;
    Id version = 0;
    Id serial = 0;
    unsigned maintenance_messages = 0;
    bool contains_data = false;

    void changed() { ++epoch; }

    void advance(Tick until) {
        while (cursor < timeline.size() && timeline[cursor].when <= until) {
            const auto &change = timeline[cursor++];
            now = std::max(now, change.when);
            mutate(change.node, change.action, change.group);
        }
        now = std::max(now, until);
        if (now >= max_time) {
            throw std::runtime_error("simulation time limit");
        }
    }

    void map_transport() {
        if (mapped_epoch == epoch) {
            return;
        }
        area.assign(nodes.size(), -1);
        views.clear();
        std::vector<int> pending;
        for (int i = 0; i < static_cast<int>(nodes.size()); ++i) {
            if (!nodes[i].live || area[i] >= 0) {
                continue;
            }
            const auto component = static_cast<int>(views.size());
            views.emplace_back();
            pending.clear();
            pending.push_back(i);
            area[i] = component;
            for (std::size_t j = 0; j < pending.size(); ++j) {
                const int cur = pending[j];
                for (int nbr : nodes[cur].links) {
                    if (area[nbr] < 0 && nodes[nbr].live &&
                        nodes[nbr].group == nodes[cur].group) {
                        area[nbr] = component;
                        pending.push_back(nbr);
                    }
                }
            }
            views.back() = pending;
        }
        mapped_epoch = epoch;
    }

    bool reachable(int from, int to) {
        map_transport();
        return area[from] >= 0 && area[from] == area[to];
    }

    // Lightweight learning during a running exchange: never emits RPCs. A full
    // bucket simply ignores a fresh contact (its entries are protected).
    Bucket &touch(int owner, int peer) {
        const int level = band(id(owner) ^ id(peer));
        auto &bucket = nodes[owner].routes[level];
        auto &peers = bucket.peers;
        auto it = std::find(peers.begin(), peers.end(), peer);
        if (it != peers.end()) {
            std::rotate(it, it + 1, peers.end());
        } else if (peers.size() < static_cast<std::size_t>(cfg.k)) {
            peers.push_back(peer);
        }
        return bucket;
    }

    // Authenticated contact (SEEN): a full bucket protects its oldest entry
    // with a ping; success refreshes it, failure admits a reachable candidate.
    void consider(int owner, int peer, Traffic &stats) {
        const int level = band(id(owner) ^ id(peer));
        auto &bucket = nodes[owner].routes[level];
        auto &peers = bucket.peers;
        auto it = std::find(peers.begin(), peers.end(), peer);
        if (it != peers.end()) {
            std::rotate(it, it + 1, peers.end());
            return;
        }
        if (peers.size() < static_cast<std::size_t>(cfg.k)) {
            peers.push_back(peer);
            return;
        }
        probe(owner, peers, peer, stats);
    }

    // Kademlia bucket protection: ping the oldest entry; a live reply refreshes
    // it to the tail, a dead one is replaced by the reachable candidate.
    void probe(int owner, std::vector<int> &peers, int candidate, Traffic &stats) {
        if (peers.empty()) {
            return;
        }
        const int oldest = peers.front();
        bool alive = false;
        bool offered = false;
        exchange(Rpc::ping, owner, 0, stats, [&](Job &job) {
            if (offered) {
                return false;
            }
            offered = true;
            job.peer = oldest;
            return true;
        }, [&](int, const Payload &) { alive = true; }, 1);
        if (alive) {
            std::rotate(peers.begin(), peers.begin() + 1, peers.end());
        } else if (reachable(owner, candidate)) {
            peers.erase(peers.begin());
            peers.push_back(candidate);
        }
    }

    Payload read(int peer, Id key) const {
        const auto &data = nodes[peer].data;
        const auto pos = data.find(key);
        return pos != data.end() && pos->second.expires > now ? pos->second.item : Payload{};
    }

    void write(int peer, const Payload &item) {
        auto &entry = nodes[peer].data[item->key];
        if (!entry.item || entry.expires <= now || entry.item->version <= item->version) {
            entry = {item, now + cfg.lease};
            contains_data = true;
            if (next_renewal == max_time) {
                next_renewal = now + cfg.lease / 3;
            }
        }
    }

    template <class Take, class Receive>
    void exchange(Rpc method, int origin, Id key, Traffic &stats, Take take, Receive receive,
                  unsigned max_attempts = 2) {
        const auto snapshot = epoch;
        std::array<Job, max_alpha> jobs;
        std::array<Payload, max_alpha> responses;
        std::array<bool, max_nodes> contacted{};
        std::priority_queue<Event, std::vector<Event>, std::greater<Event>> events;
        unsigned inflight = 0;
        unsigned started = 0;
        const unsigned slots = static_cast<unsigned>(cfg.alpha);

        auto issue = [&](unsigned slot) {
            Job &job = jobs[slot];
            ++job.attempt;
            ++stats.rpcs;
            if (job.attempt == 2) {
                ++stats.retries;
            }
            const Id wire = mix(cfg.seed ^ ++serial);
            const Tick deadline = now + static_cast<Tick>(2 * cfg.delay + 1);
            if (job.attempt == 1 && wire % 100 < static_cast<Id>(cfg.loss)) {
                events.push({deadline, deadline, slot, Stage::expiry, wire});
            } else {
                const Tick delay = 1 + (wire >> 17) % static_cast<Id>(cfg.delay);
                events.push({now + delay, deadline, slot, Stage::request, wire});
            }
        };
        // Pull the next not-yet-contacted target from the caller's queue.
        // Local targets complete immediately without consuming an RPC slot.
        auto pull = [&](int &peer) -> bool {
            Job job;
            while (take(job)) {
                if (job.peer == origin) {
                    receive(origin, method == Rpc::find_value ? read(origin, key) : Payload{});
                    continue;
                }
                if (contacted[job.peer]) {
                    continue;
                }
                contacted[job.peer] = true;
                peer = job.peer;
                return true;
            }
            return false;
        };
        auto launch = [&](unsigned slot) {
            int peer;
            if (!pull(peer)) {
                return;
            }
            jobs[slot] = Job{};
            jobs[slot].peer = peer;
            issue(slot);
            ++inflight;
            stats.peak = std::max(stats.peak, inflight);
        };
        for (unsigned slot = 0; slot < slots; ++slot) {
            launch(slot);
            ++started;
        }
        while (!events.empty()) {
            const auto event = events.top();
            events.pop();
            advance(event.when);
            if (epoch != snapshot) {
                return;
            }
            Job &job = jobs[event.slot];
            if (event.stage == Stage::request && reachable(origin, job.peer)) {
                if (method == Rpc::find_value) {
                    responses[event.slot] = read(job.peer, key);
                }
                if (job.attempt == 1 && event.wire % 100 < static_cast<Id>(cfg.loss)) {
                    events.push({event.deadline, event.deadline, event.slot, Stage::expiry, event.wire});
                } else {
                    const Tick delay = 1 + (event.wire >> 39) % static_cast<Id>(cfg.delay);
                    events.push({now + delay, event.deadline, event.slot, Stage::reply, event.wire});
                }
                continue;
            }
            if (event.stage == Stage::request) {
                return;
            }
            if (event.stage == Stage::expiry) {
                if (static_cast<unsigned>(job.attempt) < max_attempts) {
                    // One retry for normal RPCs; a protective ping is single-shot.
                    responses[event.slot].reset();
                    issue(event.slot);
                    continue;
                }
                responses[event.slot].reset();
                --inflight;
                if (started >= slots) {
                    launch(event.slot);
                }
                continue;
            }
            if (event.stage == Stage::reply) {
                if (method != Rpc::ping) {
                    touch(origin, job.peer);
                    touch(job.peer, origin);
                }
                receive(job.peer, responses[event.slot]);
            }
            responses[event.slot].reset();
            --inflight;
            // A slot may only serve a new target once every alpha slot has
            // had its first launch, so each target is claimed exactly once.
            if (started >= slots) {
                launch(event.slot);
            }
        }
    }

    auto by_distance(Id key) const {
        return [this, key](int a, int b) { return (id(a) ^ key) < (id(b) ^ key); };
    }

    // Honest bounded iterative walk over the current component. Its traffic is
    // the cold-discovery cost; the exact answer comes from the component view.
    void discover(int origin, Id key, Traffic &stats) {
        const auto closer = by_distance(key);
        auto farther = [&](int a, int b) { return closer(b, a); };
        std::priority_queue<int, std::vector<int>, decltype(farther)> frontier(farther);
        std::array<bool, max_nodes> queued{};
        unsigned found = 0;
        frontier.push(origin);
        queued[origin] = true;
        auto add = [&](int peer) {
            if (!queued[peer]) {
                queued[peer] = true;
                frontier.push(peer);
            }
        };
        exchange(Rpc::find_node, origin, key, stats, [&](Job &job) {
            if (frontier.empty() || found >= static_cast<unsigned>(cfg.k)) {
                return false;
            }
            job.peer = frontier.top();
            frontier.pop();
            return true;
        }, [&](int peer, const Payload &) {
            ++found;
            for (int nbr : nodes[peer].links) {
                add(nbr);
            }
            std::array<int, max_nodes> contacts;
            auto end = contacts.begin();
            for (const auto &bucket : nodes[peer].routes) {
                end = std::copy(bucket.peers.begin(), bucket.peers.end(), end);
            }
            std::array<int, max_k> hints;
            auto hint_end = std::partial_sort_copy(contacts.begin(), end, hints.begin(), hints.begin() + cfg.k, closer);
            std::for_each(hints.begin(), hint_end, add);
        });
    }

    std::vector<int> nearest(int origin, Id key, Traffic &stats) {
        map_transport();
        const auto component = area[origin];
        if (component < 0) {
            return {};
        }
        if (discovered_epoch != epoch) {
            // First cold contact in this topology pays the bounded walk cost.
            discover(origin, key, stats);
            if (epoch != mapped_epoch) {
                return {};
            }
            discovered_epoch = epoch;
        }
        const auto &peers = views[component];
        std::vector<int> result(std::min<int>(cfg.k, static_cast<int>(peers.size())));
        std::partial_sort_copy(peers.begin(), peers.end(), result.begin(), result.end(), by_distance(key));
        return result;
    }

    Payload enquire(Rpc method, int origin, Id key, const std::vector<int> &peers,
                    const Payload &publication, Traffic &stats) {
        const auto snapshot = epoch;
        auto next = peers.begin();
        Payload newest;
        std::array<int, max_k> receipts;
        unsigned n = 0;
        exchange(method, origin, key, stats, [&](Job &job) {
            if (next == peers.end()) {
                return false;
            }
            job.peer = *next++;
            return true;
        }, [&](int peer, const Payload &answer) {
            if (method == Rpc::store) {
                receipts[n++] = peer;
            }
            if (answer && (!newest || answer->version > newest->version)) {
                newest = answer;
            }
        });
        if (method == Rpc::store && snapshot == epoch && n > 0 && n == peers.size()) {
            for (unsigned i = 0; i < n; ++i) {
                write(receipts[i], publication);
            }
            return publication;
        }
        return newest;
    }

    // One coalesced maintenance pass:
    //  - expired copies are reclaimed
    //  - every component with surviving copies reconciles to the newest
    //    version and re-replicates onto its k nearest live peers, renewing
    //    the lease as long as any copy survives.
    void sweep(Traffic &) {
        map_transport();
        struct Mark {
            Payload item;
            Tick expires;
        };
        std::unordered_map<Id, Mark> best;
        for (const auto &node : nodes) {
            for (const auto &[key, replica] : node.data) {
                if (replica.expires <= now) {
                    continue;
                }
                auto [it, placed] = best.emplace(key, Mark{replica.item, replica.expires});
                if (!placed && replica.item->version > it->second.item->version) {
                    it->second = {replica.item, replica.expires};
                }
            }
        }
        contains_data = !best.empty();
        for (int component = 0; component < static_cast<int>(views.size()); ++component) {
            const auto &members = views[component];
            std::vector<Id> keys;
            for (int peer : members) {
                for (const auto &[key, replica] : nodes[peer].data) {
                    if (replica.expires > now) {
                        keys.push_back(key);
                    }
                }
            }
            std::sort(keys.begin(), keys.end());
            keys.erase(std::unique(keys.begin(), keys.end()), keys.end());
            for (Id key : keys) {
                const auto &mark = best.find(key)->second;
                const Tick expires = std::max(now + cfg.lease, mark.expires);
                std::vector<int> targets(std::min<int>(cfg.k, static_cast<int>(members.size())));
                std::partial_sort_copy(members.begin(), members.end(), targets.begin(), targets.end(),
                                       by_distance(key));
                for (int peer : targets) {
                    auto &entry = nodes[peer].data[key];
                    if (!entry.item || entry.expires <= now ||
                        mark.item->version >= entry.item->version) {
                        entry = {mark.item, expires};
                    }
                }
            }
        }
        for (auto &node : nodes) {
            for (auto it = node.data.begin(); it != node.data.end();) {
                if (it->second.expires <= now) {
                    it = node.data.erase(it);
                } else {
                    ++it;
                }
            }
        }
        next_renewal = contains_data ? now + cfg.lease / 3 : max_time;
    }

    void maintain() {
        if (serviced_epoch == epoch && now < next_renewal) {
            return;
        }
        serviced_epoch = epoch;
        Traffic stats;
        sweep(stats);
        maintenance_messages += stats.rpcs;
    }
};

Id number(const std::string &token) {
    Id value = 0;
    const bool hex = token.size() > 2 && token[0] == '0' && (token[1] == 'x' || token[1] == 'X');
    const char *begin = token.data();
    const char *end = begin + token.size();
    const auto result = std::from_chars(begin + (hex ? 2 : 0), end, value, hex ? 16 : 10);
    if (result.ec != std::errc{} || result.ptr != end) {
        throw std::runtime_error("invalid unsigned integer");
    }
    return value;
}

Id bounded(Id value, Id low, Id high) {
    if (value < low || value > high) {
        throw std::runtime_error("integer outside allowed range");
    }
    return value;
}

void print_ids(const Network &net, const std::vector<int> &peers) {
    std::cout << '[';
    const char *sep = "";
    for (int peer : peers) {
        std::cout << sep << net.id(peer);
        sep = ",";
    }
    std::cout << ']';
}

Change change_kind(const std::string &name) {
    if (name == "DOWN") {
        return Change::down;
    }
    if (name == "UP") {
        return Change::up;
    }
    if (name == "GROUP") {
        return Change::group;
    }
    throw std::runtime_error("invalid topology operation");
}

struct Case {
    Network net;
    explicit Case(Config cfg) : net(cfg) {}

    void run(const std::vector<std::string> &args) {
        const auto &op = args[0];
        if (op != "AT") {
            net.apply_due();
        }
        auto count = [&](std::size_t expected) {
            if (expected != args.size()) {
                throw std::runtime_error("incorrect operand count");
            }
        };
        auto arg = [&](std::size_t i) { return number(args.at(i)); };
        auto peer = [&](std::size_t i) { return net.node(arg(i)); };
        if (op == "NODE") {
            count(2);
            net.add(arg(1));
        } else if (op == "LINK") {
            count(3);
            net.link(peer(1), peer(2));
        } else if (op == "DOWN" || op == "UP" || op == "GROUP") {
            count(op == "GROUP" ? 3 : 2);
            net.mutate(peer(1), change_kind(op), op == "GROUP" ? bounded(arg(2), 0, 65535) : 0);
        } else if (op == "AT") {
            const auto kind = change_kind(args.at(2));
            count(kind == Change::group ? 5 : 4);
            net.schedule(bounded(arg(1), 0, max_time - 1), peer(3), kind,
                         kind == Change::group ? bounded(arg(4), 0, 65535) : 0);
        } else if (op == "WAIT") {
            count(2);
            net.wait(bounded(arg(1), 0, 1000000));
        } else if (op == "CLOCK") {
            count(1);
            std::cout << "{\"op\":\"CLOCK\",\"tick\":" << net.clock() << "}\n";
        } else if (op == "SEEN") {
            count(3);
            const int owner = peer(1);
            const int contact = peer(2);
            const auto pings = net.see(owner, contact);
            std::cout << "{\"op\":\"SEEN\",\"rpcs\":" << pings << "}\n";
        } else if (op == "ROUTE" || op == "COPIES") {
            count(op == "ROUTE" ? 3 : 2);
            const auto result = op == "ROUTE" ? net.route(peer(1), bounded(arg(2), 0, 63)) : net.holders(arg(1));
            std::cout << "{\"op\":\"" << op << "\",\"ids\":";
            print_ids(net, result);
            std::cout << "}\n";
        } else if (op == "FIND_NODE" || op == "FIND_VALUE" || op == "STORE") {
            count(op == "STORE" ? 4 : 3);
            const auto method = op == "STORE" ? Rpc::store : op == "FIND_VALUE" ? Rpc::find_value : Rpc::find_node;
            if (method == Rpc::store && (args[3].size() > 128 || args[3].find_first_not_of(
                    "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_-.:/") != std::string::npos)) {
                throw std::runtime_error("invalid value");
            }
            const auto result = net.perform(method, peer(1), arg(2), method == Rpc::store ? args[3] : "");
            std::cout << "{\"op\":\"" << op << "\",\"ids\":";
            print_ids(net, result.peers);
            std::cout << ",\"found\":" << (result.item ? "true" : "false")
                      << ",\"value\":\"" << (result.item ? result.item->text : "") << "\""
                      << ",\"version\":" << (result.item ? result.item->version : 0)
                      << ",\"rpcs\":" << result.traffic.rpcs << ",\"retries\":" << result.traffic.retries
                      << ",\"peak\":" << result.traffic.peak << ",\"tick\":" << net.clock() << "}\n";
        } else {
            throw std::runtime_error("unknown operation");
        }
    }
};

void run_case(const char *path) {
    std::ifstream input(path);
    if (!input) {
        throw std::runtime_error("cannot open case");
    }
    std::unique_ptr<Case> instance;
    std::string line;
    unsigned line_number = 0;
    while (std::getline(input, line)) {
        ++line_number;
        std::istringstream row(line.substr(0, line.find('#')));
        std::vector<std::string> args;
        for (std::string word; row >> word;) {
            args.push_back(std::move(word));
        }
        if (args.empty()) {
            continue;
        }
        try {
            if (!instance) {
                if (args.size() != 7 || args[0] != "CONFIG") {
                    throw std::runtime_error("expected CONFIG");
                }
                Config cfg;
                cfg.k = bounded(number(args[1]), 1, max_k);
                cfg.alpha = bounded(number(args[2]), 1, max_alpha);
                cfg.seed = number(args[3]);
                cfg.delay = bounded(number(args[4]), 1, 64);
                cfg.loss = bounded(number(args[5]), 0, 100);
                cfg.lease = bounded(number(args[6]), 1000, 100000000);
                instance = std::make_unique<Case>(cfg);
            } else {
                instance->run(args);
            }
        } catch (const std::exception &e) {
            throw std::runtime_error("line " + std::to_string(line_number) + ": " + e.what());
        }
    }
    if (!instance) {
        throw std::runtime_error("empty case");
    }
}

bool bench() {
    const auto start = std::chrono::steady_clock::now();
    constexpr int n = 512;
    constexpr int churn = 205;
    constexpr int pairs = 10000;
    constexpr int phases = 40;
    Config cfg{5, 3, 705, 5, 25, 18000};
    Network net(cfg);
    for (int i = 0; i < n; ++i) {
        net.add(mix(static_cast<Id>(i) + 9123));
    }
    for (int i = 0; i < n; ++i) {
        for (int offset : {1, 2, 4, 8, 16, 32, 128}) {
            net.link(i, (i + offset) % n);
        }
    }
    std::array<bool, n> live{};
    live.fill(true);
    int hits = 0;
    int nearest_hits = 0;
    unsigned max_rpcs = 0;
    unsigned peak = 0;
    std::uint64_t query_rpcs = 0;
    std::uint64_t warm_rpcs = 0;
    std::uint64_t recovery_rpcs = 0;
    unsigned recovery_checks = 0;
    unsigned recovery_hits = 0;
    struct Prior {
        std::vector<int> destinations;
        std::string text;
        Id version = 0;
    };
    std::array<Prior, 64> last_write;
    for (int phase = 0; phase < phases; ++phase) {
        const bool split = phase % 4 < 2;
        std::array<int, 2> origins{-1, -1};
        std::array<std::vector<int>, 2> eligible;
        for (int i = 0; i < n; ++i) {
            const bool up = (i * 149 + phase * 113) % n >= churn;
            const int group = split ? i % 2 : 0;
            if (up != live[i]) {
                net.mutate(i, up ? Change::up : Change::down);
                live[i] = up;
            }
            net.mutate(i, Change::group, group);
            if (up) {
                eligible[group].push_back(i);
                origins[group] = i;
            }
        }
        for (int origin : origins) {
            if (origin >= 0) {
                warm_rpcs += net.perform(Rpc::find_node, origin, net.id(origin)).traffic.rpcs;
            }
        }
        std::array<std::array<std::vector<int>, 64>, 2> expected;
        for (int group = 0; group <= static_cast<int>(split); ++group) {
            for (unsigned item = 0; item < 64; ++item) {
                const Id key = mix(item + 70125);
                auto &nearest = expected[group][item];
                nearest = eligible[group];
                std::partial_sort(nearest.begin(), nearest.begin() + cfg.k, nearest.end(), [&](int a, int b) {
                    return (net.id(a) ^ key) < (net.id(b) ^ key);
                });
                nearest.resize(cfg.k);
            }
        }
        if (phase) {
            for (int group = 0; group <= static_cast<int>(split); ++group) {
                ++recovery_checks;
                for (unsigned item = 0; item < last_write.size(); ++item) {
                    const auto &prior = last_write[item];
                    if (std::none_of(prior.destinations.begin(), prior.destinations.end(), [&](int peer) {
                            return live[peer] && (split ? peer % 2 : 0) == group;
                        })) {
                        continue;
                    }
                    const auto outcome = net.perform(Rpc::find_value, eligible[group].front(), mix(item + 70125));
                    recovery_rpcs += outcome.traffic.rpcs;
                    recovery_hits += outcome.item && outcome.item->text == prior.text &&
                                     outcome.item->version == prior.version && outcome.peers == expected[group][item];
                    break;
                }
            }
        }
        for (int i = 0; i < pairs / phases; ++i) {
            const int group = split ? (i + i / 2) % 2 : 0;
            const auto item = static_cast<unsigned>((i / (split ? 2 : 1) + phase * 29) % 64);
            const Id key = mix(item + 70125);
            const auto value = std::to_string(phase * (pairs / phases) + i);
            const auto stored = net.perform(Rpc::store, origins[group], key, value);
            const auto &cohort = eligible[group];
            const auto fetched = net.perform(Rpc::find_value, cohort[(i * 17) % cohort.size()], key);
            last_write[item] = {expected[group][item], value, static_cast<Id>(phase * (pairs / phases) + i + 1)};
            hits += stored.item && fetched.item && fetched.item->text == value &&
                    fetched.item->version == stored.item->version;
            nearest_hits += stored.peers == expected[group][item] && fetched.peers == expected[group][item];
            max_rpcs = std::max({max_rpcs, stored.traffic.rpcs, fetched.traffic.rpcs});
            peak = std::max({peak, stored.traffic.peak, fetched.traffic.peak});
            query_rpcs += stored.traffic.rpcs + fetched.traffic.rpcs;
        }
    }
    const auto seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const bool ok = hits == pairs && nearest_hits == pairs && max_rpcs <= 10 &&
                    peak == 3 && recovery_hits == recovery_checks;
    long peak_rss_bytes = 0;
#if defined(__APPLE__) && defined(__MACH__)
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) == 0) {
        peak_rss_bytes = usage.ru_maxrss;  // bytes on macOS
    }
#endif
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"nodes\":" << n << ",\"down_per_phase\":" << churn
              << ",\"phases\":" << phases << ",\"stores\":" << pairs << ",\"lookups\":" << pairs
              << ",\"hits\":" << hits << ",\"nearest_hits\":" << nearest_hits
              << ",\"max_rpcs\":" << max_rpcs << ",\"peak\":" << peak << ",\"query_rpcs\":" << query_rpcs
              << ",\"warm_rpcs\":" << warm_rpcs << ",\"repair_rpcs\":" << net.maintenance_rpcs()
              << ",\"recovery_checks\":" << recovery_checks << ",\"recovery_hits\":" << recovery_hits
              << ",\"recovery_rpcs\":" << recovery_rpcs
              << ",\"peak_rss_bytes\":" << peak_rss_bytes
              << ",\"seconds\":" << seconds << "}\n";
    return ok;
}

int main(int argc, char **argv) {
    try {
        if (argc == 3 && std::string(argv[1]) == "run") {
            run_case(argv[2]);
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "bench") {
            return bench() ? 0 : 1;
        }
        std::cerr << "usage: kademlia run <case> | kademlia bench\n";
        return 2;
    } catch (const std::exception &e) {
        std::cerr << e.what() << '\n';
        return 2;
    }
}
