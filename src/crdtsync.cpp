#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {
constexpr unsigned max_replicas = 16;
constexpr unsigned sequence_bits = 28;
constexpr uint32_t sequence_mask = (1u << sequence_bits) - 1;
using Dot = uint32_t;
using Clock = std::array<uint32_t, max_replicas>;
constexpr Dot root = 0;

unsigned origin(Dot id) { return id >> sequence_bits; }
uint32_t sequence(Dot id) { return id & sequence_mask; }
Dot dot(unsigned replica, uint32_t seq) { return (replica << sequence_bits) | seq; }

uint64_t hash_bytes(std::string_view text) {
    uint64_t value = 14695981039346656037ULL;
    for (unsigned char byte : text) value = (value ^ byte) * 1099511628211ULL;
    return value;
}

std::string hex64(uint64_t value) {
    std::ostringstream out;
    out << std::hex << std::setfill('0') << std::setw(16) << value;
    return out.str();
}

constexpr char hex_digits[] = "0123456789abcdef";

std::string json_string(std::string_view text) {
    std::string out = "\"";
    for (char byte : text) {
        if (byte == '"' || byte == '\\') out += '\\';
        out += byte;
    }
    out += '"';
    return out;
}

enum class Kind : uint8_t { add, remove, put, insert, erase };

struct Operation {
    Dot id = root;
    Kind kind = Kind::add;
    uint8_t byte = 0;
    Dot anchor = root;
    uint64_t stamp = 0;
    Clock context{};
    std::string key;
    std::string value;
    std::vector<Dot> observed;

    size_t wire_size(unsigned replicas) const {
        // Kind, dot, timestamp and causal context precede the kind-specific fields.
        const size_t header = 13 + 4 * replicas;
        switch (kind) {
            case Kind::add: return header + 4 + key.size();
            case Kind::remove: return header + 8 + key.size() + 4 * observed.size();
            case Kind::put: return header + 8 + key.size() + value.size();
            case Kind::insert: return header + 5;
            case Kind::erase: return header + 4;
        }
        throw std::logic_error("unknown operation");
    }
};

bool later(const Operation& a, const Operation& b) {
    if (a.stamp != b.stamp) return a.stamp > b.stamp;
    return origin(a.id) > origin(b.id);
}

struct SyncStats {
    size_t sent_ops = 0;
    size_t payload_bytes = 0;
    size_t digest_checks = 0;
    size_t branch_checks = 0;
    size_t leaf_checks = 0;
    bool blocked = false;

    size_t sent_bytes() const {
        return payload_bytes + 16 * digest_checks + 4 * branch_checks + 16 * leaf_checks;
    }
};

class History {
    std::array<std::vector<uint64_t>, max_replicas> masks_;
    std::vector<Dot> edits_;
    Clock newest_{};

public:
    bool contains(Dot id) const {
        if (id == root) return false;
        const uint32_t index = sequence(id) - 1;
        const auto& masks = masks_[origin(id)];
        return (index >> 6) < masks.size() && ((masks[index >> 6] >> (index & 63)) & 1u);
    }

    bool record(const Operation& op) {
        const unsigned r = origin(op.id);
        const uint32_t index = sequence(op.id) - 1;
        auto& masks = masks_[r];
        if (masks.size() <= (index >> 6)) masks.resize((index >> 6) + 1);
        const uint64_t flag = uint64_t{1} << (index & 63);
        if (masks[index >> 6] & flag) return false;
        masks[index >> 6] |= flag;
        newest_[r] = std::max(newest_[r], sequence(op.id));
        edits_.push_back(op.id);
        return true;
    }

    const Clock& newest() const { return newest_; }

    template <class Send>
    void difference(const History& other, unsigned, SyncStats&, const Send& send) const {
        for (Dot id : edits_) send(id, true);
        for (Dot id : other.edits_) send(id, false);
    }
};

class Store {
    std::array<std::vector<Operation>, max_replicas> operations_;

public:
    const Operation& get(Dot id) const { return operations_[origin(id)][sequence(id) - 1]; }

    uint32_t size(unsigned replica) const {
        return static_cast<uint32_t>(operations_[replica].size());
    }

    const Operation& append(Operation op) {
        auto& log = operations_[origin(op.id)];
        log.push_back(std::move(op));
        return log.back();
    }
};

class Text {
    static constexpr unsigned invisible_byte = 256;
    struct Node {
        Dot first_child = root;
        Dot next_sibling = root;
        uint16_t byte = invisible_byte;
    };

    std::array<std::vector<Node>, max_replicas> nodes_;
    Node root_;
    std::unordered_set<Dot> tombstones_;

    Node& ensure(Dot id) {
        if (id == root) return root_;
        auto& group = nodes_[origin(id)];
        if (group.size() < sequence(id)) group.resize(sequence(id));
        return group[sequence(id) - 1];
    }

    const Node& get(Dot id) const {
        return id == root ? root_ : nodes_[origin(id)][sequence(id) - 1];
    }

public:
    void insert(const Operation& op, const History& history) {
        const Dot anchor = history.contains(op.anchor) ? op.anchor : root;
        ensure(anchor);
        ensure(op.id);
        auto& parent = ensure(anchor);
        auto& child = ensure(op.id);
        child.next_sibling = parent.first_child;
        parent.first_child = op.id;
        if (!tombstones_.count(op.id)) child.byte = op.byte;
    }

    void erase(Dot id, bool present) {
        if (!present) return;
        auto& node = ensure(id);
        if (node.byte != invisible_byte) tombstones_.insert(id);
        node.byte = invisible_byte;
    }

    size_t reclaim(Dot id) { return tombstones_.erase(id); }
    size_t tombstones() const { return tombstones_.size(); }

    std::string render(const Store& store) const {
        std::string out;
        std::vector<Dot> stack{root};
        std::vector<Dot> siblings;
        while (!stack.empty()) {
            const Dot id = stack.back();
            stack.pop_back();
            const auto& node = get(id);
            if (node.byte != invisible_byte) {
                out += hex_digits[node.byte >> 4];
                out += hex_digits[node.byte & 15];
            }
            siblings.clear();
            for (Dot child = node.first_child; child != root; child = get(child).next_sibling) {
                siblings.push_back(child);
            }
            // Push the oldest first so the newest sibling is visited first.
            std::sort(siblings.begin(), siblings.end(), [&](Dot a, Dot b) {
                return later(store.get(b), store.get(a));
            });
            stack.insert(stack.end(), siblings.begin(), siblings.end());
        }
        return out;
    }
};

struct Replica {
    History history;
    Clock observed{};
    uint64_t stamp = 0;
    std::unordered_map<std::string, std::vector<Dot>> elements;
    std::unordered_set<Dot> set_tombstones;
    std::unordered_map<std::string, Dot> registers;
    Text text;

    bool receive(const Operation& op, const Store& log, unsigned replicas) {
        if (!history.record(op)) return false;
        stamp = std::max(stamp, op.stamp);
        for (unsigned i = 0; i < replicas; ++i) observed[i] = std::max(observed[i], op.context[i]);
        observed[origin(op.id)] = std::max(observed[origin(op.id)], sequence(op.id));
        switch (op.kind) {
            case Kind::add:
                if (!set_tombstones.count(op.id)) elements[op.key].push_back(op.id);
                break;
            case Kind::remove: {
                for (Dot tag : op.observed) {
                    if (!history.contains(tag)) set_tombstones.insert(tag);
                }
                auto it = elements.find(op.key);
                if (it != elements.end()) {
                    set_tombstones.insert(it->second.begin(), it->second.end());
                    elements.erase(it);
                }
                break;
            }
            case Kind::put: {
                auto [it, inserted] = registers.emplace(op.key, op.id);
                if (!inserted && op.stamp >= log.get(it->second).stamp) it->second = op.id;
                break;
            }
            case Kind::insert:
                text.insert(op, history);
                break;
            case Kind::erase:
                text.erase(op.anchor, history.contains(op.anchor));
                break;
        }
        return true;
    }

    Clock frontier(const Store&, unsigned) const { return history.newest(); }

    size_t reclaim(const Operation& op) {
        size_t count = 0;
        if (op.kind == Kind::remove) {
            for (Dot tag : op.observed) count += set_tombstones.erase(tag);
        } else if (op.kind == Kind::erase) {
            count += text.reclaim(op.anchor);
        }
        return count;
    }

    std::string visible(const Store& log) const {
        std::vector<std::string_view> keys;
        keys.reserve(std::max(elements.size(), registers.size()));
        for (const auto& entry : elements) keys.push_back(entry.first);
        std::sort(keys.begin(), keys.end());
        std::string out = "\"set\":[";
        for (size_t i = 0; i < keys.size(); ++i) {
            if (i != 0) out += ',';
            out += json_string(keys[i]);
        }
        out += "],\"map\":{";
        keys.clear();
        for (const auto& entry : registers) keys.push_back(entry.first);
        std::sort(keys.begin(), keys.end());
        for (size_t i = 0; i < keys.size(); ++i) {
            if (i != 0) out += ',';
            // The register's winning operation already owns the key.
            const auto& entry = log.get(registers.at(std::string(keys[i])));
            out += json_string(entry.key) + ':' + json_string(entry.value);
        }
        return out + "},\"text_hex\":\"" + text.render(log) + '"';
    }

    size_t tombstones() const { return set_tombstones.size() + text.tombstones(); }
};

class Cluster {
    unsigned count_;
    std::vector<Replica> replicas_;
    Store log_;
    std::array<uint16_t, max_replicas> links_{};
    std::array<std::vector<uint16_t>, max_replicas> senders_;
    Clock reclaimed_{};

    Replica& replica(unsigned r) { return replicas_[r]; }
    const Replica& replica(unsigned r) const { return replicas_[r]; }

    bool connected(unsigned a, unsigned b) const { return (links_[a] & (1u << b)) != 0; }

public:
    explicit Cluster(unsigned count) : count_(count), replicas_(count) {
        for (auto& mask : links_) mask = static_cast<uint16_t>((1u << count) - 1);
    }

    void link(unsigned a, unsigned b, bool up) {
        if (up) {
            links_[a] |= 1u << b;
            links_[b] |= 1u << a;
        } else {
            links_[a] &= ~(1u << b);
            links_[b] &= ~(1u << a);
        }
    }

    Dot edit(unsigned r, Kind kind, std::string key = {}, std::string value = {},
             Dot anchor = root, uint8_t byte = 0) {
        auto& local = replica(r);
        if (anchor != root && (!local.history.contains(anchor) || log_.get(anchor).kind != Kind::insert)) {
            throw std::runtime_error("anchor is not a locally known insertion");
        }
        if (log_.size(r) == sequence_mask) throw std::runtime_error("operation limit exceeded");
        Operation op;
        op.id = dot(r, log_.size(r) + 1);
        op.kind = kind;
        op.byte = byte;
        op.anchor = anchor;
        op.stamp = local.stamp + 1;
        op.context = local.observed;
        op.key = std::move(key);
        op.value = std::move(value);
        if (kind == Kind::remove) {
            auto it = local.elements.find(op.key);
            if (it != local.elements.end()) {
                op.observed = it->second;
                std::sort(op.observed.begin(), op.observed.end());
            }
        }
        const auto& saved = log_.append(std::move(op));
        senders_[r].push_back(0);
        local.receive(saved, log_, count_);
        return saved.id;
    }

    void broadcast(unsigned r, Dot id) {
        if (!replica(r).history.contains(id)) throw std::runtime_error("unknown broadcast operation");
        senders_[origin(id)][sequence(id) - 1] |= 1u << r;
    }

    std::pair<bool, bool> deliver(unsigned r, Dot id) {
        const auto& senders = senders_[origin(id)];
        if (sequence(id) > senders.size() ||
            !(senders[sequence(id) - 1] & links_[r] & ~(1u << r))) return {false, false};
        return {true, replica(r).receive(log_.get(id), log_, count_)};
    }

    SyncStats sync(unsigned a, unsigned b) {
        SyncStats stats;
        if (a == b) return stats;
        if (!connected(a, b)) {
            stats.blocked = true;
            return stats;
        }
        std::vector<std::pair<Dot, bool>> delta;
        replica(a).history.difference(replica(b).history, count_, stats,
                                      [&](Dot id, bool from_a) { delta.emplace_back(id, from_a); });
        for (auto [id, from_a] : delta) {
            const auto& op = log_.get(id);
            ++stats.sent_ops;
            stats.payload_bytes += op.wire_size(count_);
            replica(from_a ? b : a).receive(op, log_, count_);
        }
        return stats;
    }

    Clock frontier(unsigned r) const { return replica(r).frontier(log_, count_); }

    std::pair<Clock, size_t> collect() {
        Clock stable = frontier(0);
        for (unsigned r = 1; r < count_; ++r) {
            const Clock causal = frontier(r);
            for (unsigned i = 0; i < count_; ++i) stable[i] = std::max(stable[i], causal[i]);
        }
        size_t count = 0;
        for (unsigned i = 0; i < count_; ++i) {
            auto& head = reclaimed_[i];
            while (head < stable[i]) {
                const auto& op = log_.get(dot(i, ++head));
                if (op.kind != Kind::remove && op.kind != Kind::erase) continue;
                for (auto& local : replicas_) count += local.reclaim(op);
            }
        }
        return {stable, count};
    }

    std::string visible(unsigned r) const { return replica(r).visible(log_); }
    size_t tombstones(unsigned r) const { return replica(r).tombstones(); }
};

unsigned number(std::string_view token, unsigned min, unsigned max) {
    unsigned value = 0;
    const auto result = std::from_chars(token.data(), token.data() + token.size(), value);
    if (result.ec != std::errc{} || result.ptr != token.data() + token.size() || value < min || value > max) {
        throw std::runtime_error("invalid number");
    }
    return value;
}

Dot parse_dot(std::string_view token, unsigned count, bool allow_root = false) {
    if (allow_root && token == "ROOT") return root;
    const size_t colon = token.find(':');
    if (colon == std::string_view::npos) throw std::runtime_error("invalid operation id");
    const unsigned r = number(token.substr(0, colon), 1, count) - 1;
    return dot(r, number(token.substr(colon + 1), 1, sequence_mask));
}

uint8_t parse_byte(std::string_view token) {
    unsigned value = 0;
    const auto result = std::from_chars(token.data(), token.data() + token.size(), value, 16);
    if (token.size() != 2 || result.ec != std::errc{} || result.ptr != token.data() + token.size()) {
        throw std::runtime_error("expected a two-digit hex byte");
    }
    return static_cast<uint8_t>(value);
}

void print_clock(const Clock& clock, unsigned count) {
    std::cout << '[';
    for (unsigned i = 0; i < count; ++i) {
        if (i != 0) std::cout << ',';
        std::cout << clock[i];
    }
    std::cout << ']';
}

void run_script(std::istream& source) {
    std::unique_ptr<Cluster> cluster;
    unsigned count = 0;
    size_t line_number = 0;
    std::string line;
    while (std::getline(source, line)) {
        ++line_number;
        try {
            std::istringstream row(line);
            std::vector<std::string> args;
            std::string token;
            if (!(row >> token) || token[0] == '#') continue;
            do {
                for (unsigned char byte : token) {
                    if (byte < 33 || byte > 126) throw std::runtime_error("non-ASCII token");
                }
                args.push_back(token);
            } while (row >> token);

            const auto& cmd = args.front();
            const auto arity = [&](size_t size) {
                if (args.size() != size) throw std::runtime_error("wrong number of arguments");
            };
            if (!cluster) {
                if (cmd != "REPLICAS") throw std::runtime_error("expected REPLICAS");
                arity(2);
                count = number(args[1], 1, max_replicas);
                cluster = std::make_unique<Cluster>(count);
                continue;
            }
            const auto replica = [&](size_t i) { return number(args[i], 1, count) - 1; };
            Dot created = root;
            if (cmd == "ADD" || cmd == "REMOVE") {
                arity(3);
                created = cluster->edit(replica(1), cmd == "ADD" ? Kind::add : Kind::remove, args[2]);
            } else if (cmd == "PUT") {
                arity(4);
                created = cluster->edit(replica(1), Kind::put, args[2], args[3]);
            } else if (cmd == "INSERT") {
                arity(4);
                created = cluster->edit(replica(1), Kind::insert, {}, {},
                                        parse_dot(args[2], count, true), parse_byte(args[3]));
            } else if (cmd == "DELETE") {
                arity(3);
                created = cluster->edit(replica(1), Kind::erase, {}, {}, parse_dot(args[2], count));
            } else if (cmd == "LINK") {
                arity(4);
                const auto a = replica(1);
                const auto b = replica(2);
                if (a == b || (args[3] != "UP" && args[3] != "DOWN")) {
                    throw std::runtime_error("invalid link");
                }
                cluster->link(a, b, args[3] == "UP");
            } else if (cmd == "BROADCAST") {
                arity(3);
                cluster->broadcast(replica(1), parse_dot(args[2], count));
            } else if (cmd == "DELIVER") {
                arity(3);
                auto [accepted, fresh] = cluster->deliver(replica(1), parse_dot(args[2], count));
                std::cout << "{\"op\":\"deliver\",\"accepted\":" << accepted << ",\"new\":" << fresh << "}\n";
            } else if (cmd == "SYNC_ANTI_ENTROPY") {
                arity(3);
                const auto stats = cluster->sync(replica(1), replica(2));
                std::cout << "{\"op\":\"sync\",\"blocked\":" << stats.blocked
                          << ",\"sent_ops\":" << stats.sent_ops << ",\"sent_bytes\":" << stats.sent_bytes()
                          << ",\"payload_bytes\":" << stats.payload_bytes << ",\"digest_checks\":" << stats.digest_checks
                          << ",\"branch_checks\":" << stats.branch_checks << ",\"leaf_checks\":" << stats.leaf_checks
                          << "}\n";
            } else if (cmd == "GC_TOMBSTONES") {
                arity(1);
                auto [stable, reclaimed] = cluster->collect();
                std::cout << "{\"op\":\"gc\",\"reclaimed\":" << reclaimed << ",\"stable\":";
                print_clock(stable, count);
                std::cout << "}\n";
            } else if (cmd == "FRONTIER" || cmd == "STATE") {
                arity(2);
                const unsigned r = replica(1);
                if (cmd == "FRONTIER") {
                    std::cout << "{\"op\":\"frontier\",\"replica\":" << r + 1 << ",\"clock\":";
                    print_clock(cluster->frontier(r), count);
                    std::cout << "}\n";
                } else {
                    const auto state = cluster->visible(r);
                    std::cout << "{\"op\":\"state\",\"replica\":" << r + 1 << ',' << state
                              << ",\"digest\":\"" << hex64(hash_bytes(state))
                              << "\",\"tombstones\":" << cluster->tombstones(r) << "}\n";
                }
            } else {
                throw std::runtime_error("unknown command");
            }
            if (created != root) {
                std::cout << "{\"op\":\"edit\",\"id\":\"" << origin(created) + 1 << ':' << sequence(created) << "\"}\n";
            }
        } catch (const std::exception& error) {
            throw std::runtime_error("line " + std::to_string(line_number) + ": " + error.what());
        }
    }
    if (source.bad()) throw std::runtime_error("could not read input");
    if (!cluster) throw std::runtime_error("missing REPLICAS");
}

bool bench() {
    using std::chrono::steady_clock;
    constexpr unsigned replicas = 8;
    constexpr unsigned ops = 60000;
    constexpr unsigned rounds = 50;
    constexpr unsigned initial = ops - 2 * rounds;
    const auto start = steady_clock::now();
    Cluster cluster(replicas);
    for (unsigned a = 0; a < 4; ++a) {
        for (unsigned b = 4; b < replicas; ++b) cluster.link(a, b, false);
    }

    std::array<Dot, replicas> anchors{};
    std::vector<Dot> traffic;
    traffic.reserve(initial);
    for (unsigned i = 0; i < initial; ++i) {
        const unsigned r = i % replicas;
        const unsigned round = i / replicas;
        const std::string key = "k" + std::to_string((round / 6) % 251);
        Dot id;
        switch (round % 6) {
            case 0: id = cluster.edit(r, Kind::add, key); break;
            case 1: id = cluster.edit(r, Kind::put, key, std::to_string(i)); break;
            case 2:
                id = cluster.edit(r, Kind::insert, {}, {}, anchors[r], static_cast<uint8_t>(i));
                anchors[r] = id;
                break;
            case 3: id = cluster.edit(r, Kind::remove, key); break;
            case 4: id = cluster.edit(r, Kind::erase, {}, {}, anchors[r]); break;
            default:
                id = cluster.edit(r, Kind::insert, {}, {}, anchors[r], static_cast<uint8_t>(i >> 3));
                if (round % 24 == 5) anchors[r] = id;
                break;
        }
        cluster.broadcast(r, id);
        traffic.push_back(id);
    }

    std::mt19937 random(220);
    unsigned duplicate_deliveries = 0;
    unsigned blocked_deliveries = 0;
    for (unsigned pass = 0; pass < 2; ++pass) {
        std::shuffle(traffic.begin(), traffic.end(), random);
        for (Dot id : traffic) {
            const unsigned from = origin(id);
            const unsigned group = (from / 4) * 4;
            for (unsigned r = group; r < group + 4; ++r) {
                if (r == from) continue;
                auto [accepted, fresh] = cluster.deliver(r, id);
                duplicate_deliveries += accepted && !fresh;
            }
            if (pass == 0 && sequence(id) == 1) {
                blocked_deliveries += !cluster.deliver((from + 4) % replicas, id).first;
            }
        }
    }
    for (unsigned a = 0; a < 4; ++a) {
        for (unsigned b = 4; b < replicas; ++b) cluster.link(a, b, true);
    }
    cluster.sync(0, 4);
    for (unsigned r = 1; r < replicas; ++r) {
        if (r != 4) cluster.sync(0, r);
    }
    size_t sent_ops = 0;
    size_t sent_bytes = 0;
    size_t payload_bytes = 0;
    size_t ideal_bytes = 0;
    size_t max_round_sent_ops = 0;
    double max_round_byte_amp = 0;
    for (unsigned round = 0; round < rounds; ++round) {
        const auto key = "recent" + std::to_string(round % 10);
        cluster.edit(0, Kind::put, key, "a");
        cluster.edit(1, Kind::put, key, "b");
        const size_t ideal_round = 2 * (13 + 4 * replicas + 8 + key.size() + 1);
        ideal_bytes += ideal_round;
        const auto stats = cluster.sync(0, 1);
        max_round_sent_ops = std::max(max_round_sent_ops, stats.sent_ops);
        max_round_byte_amp = std::max(max_round_byte_amp, static_cast<double>(stats.sent_bytes()) / ideal_round);
        sent_ops += stats.sent_ops;
        sent_bytes += stats.sent_bytes();
        payload_bytes += stats.payload_bytes;
    }
    for (unsigned r = 2; r < replicas; ++r) cluster.sync(0, r);
    cluster.collect();

    std::array<uint64_t, replicas> hashes{};
    const auto expected = cluster.visible(0);
    bool converged = true;
    for (unsigned r = 0; r < replicas; ++r) {
        const auto state = r == 0 ? expected : cluster.visible(r);
        hashes[r] = hash_bytes(state);
        converged = converged && state == expected;
    }
    const double byte_amp = static_cast<double>(sent_bytes) / ideal_bytes;
    const double seconds = std::chrono::duration<double>(steady_clock::now() - start).count();
    const bool ok = converged && sent_ops == 2 * rounds && max_round_sent_ops == 2 &&
                    payload_bytes == ideal_bytes && max_round_byte_amp <= 18.0 && seconds <= 0.65 &&
                    duplicate_deliveries == 3 * initial && blocked_deliveries == replicas;
    std::cout << "{\"ok\":" << ok << ",\"converged\":" << converged << ",\"replicas\":" << replicas
              << ",\"ops\":" << ops << ",\"sync_rounds\":" << rounds
              << ",\"duplicate_deliveries\":" << duplicate_deliveries
              << ",\"blocked_deliveries\":" << blocked_deliveries
              << ",\"sent_ops\":" << sent_ops << ",\"sent_bytes\":" << sent_bytes
              << ",\"payload_bytes\":" << payload_bytes << ",\"ideal_bytes\":" << ideal_bytes
              << ",\"byte_amp\":" << byte_amp << ",\"max_round_sent_ops\":" << max_round_sent_ops
              << ",\"max_round_byte_amp\":" << max_round_byte_amp
              << ",\"seconds\":" << std::setprecision(8) << seconds
              << ",\"hashes\":[";
    for (unsigned r = 0; r < replicas; ++r) {
        if (r != 0) std::cout << ',';
        std::cout << '"' << hex64(hashes[r]) << '"';
    }
    std::cout << "]}\n";
    return ok;
}
}  // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cout << std::boolalpha;
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            std::ifstream source(argv[2]);
            if (!source) throw std::runtime_error("could not open input");
            run_script(source);
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "bench") return bench() ? 0 : 1;
        std::cerr << "usage: crdtsync run <ops.txt> | crdtsync bench\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
    }
    return 2;
}
