#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <exception>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace {
using Value = std::int64_t;
using Bound = std::optional<std::string_view>;
using Row = std::pair<std::string, Value>;

unsigned byte(char c) { return static_cast<unsigned char>(c); }
char symbol(unsigned n) { return static_cast<char>(static_cast<unsigned char>(n)); }

void consume(std::string_view& view, std::size_t bytes) { view = view.substr(bytes); }

struct Node;

enum class Tier : unsigned { four, sixteen, forty_eight, two_fifty_six };

struct State {
    State(Tier t, std::string text, std::optional<Value> v)
        : segment(std::move(text)), terminal(v), tier(t) {}
    virtual ~State() = default;

    virtual Node* get(unsigned edge) const = 0;
    // Return the next edge in [edge, last], replacing edge with its actual label.
    virtual Node* next(unsigned& edge, unsigned last) const = 0;
    virtual void append(unsigned edge, Node* child) = 0;

    std::string segment;
    std::optional<Value> terminal;
    Tier tier;
    unsigned count = 0;
};

template <std::size_t Capacity, Tier Kind>
struct SmallNode : State {
    SmallNode(std::string text, std::optional<Value> v)
        : State(Kind, std::move(text), v) {}

    Node* get(unsigned edge) const override {
        unsigned label = edge;
        return next(label, edge);
    }

    Node* next(unsigned& edge, unsigned last) const override {
        auto end = labels.begin() + count;
        auto it = std::lower_bound(labels.begin(), end, edge);
        if (it == end || *it > last) return nullptr;
        edge = *it;
        return links[static_cast<std::size_t>(it - labels.begin())];
    }

    void append(unsigned edge, Node* child) override {
        labels[count] = static_cast<unsigned char>(edge);
        links[count++] = child;
    }

    std::array<unsigned char, Capacity> labels{};
    std::array<Node*, Capacity> links{};
};

using Node4 = SmallNode<4, Tier::four>;
using Node16 = SmallNode<16, Tier::sixteen>;

struct Node48 : State {
    Node48(std::string text, std::optional<Value> v)
        : State(Tier::forty_eight, std::move(text), v) {}

    Node* get(unsigned edge) const override {
        unsigned slot = slots[edge];
        return slot == 0 ? nullptr : links[slot - 1];
    }

    Node* next(unsigned& edge, unsigned last) const override {
        for (; edge <= last; ++edge) {
            if (Node* child = get(edge)) return child;
        }
        return nullptr;
    }

    void append(unsigned edge, Node* child) override {
        links[count++] = child;
        slots[edge] = static_cast<unsigned char>(count);
    }

    std::array<unsigned char, 256> slots{};
    std::array<Node*, 48> links{};
};

struct Node256 : State {
    Node256(std::string text, std::optional<Value> v)
        : State(Tier::two_fifty_six, std::move(text), v) {}

    Node* get(unsigned edge) const override { return links[edge]; }

    Node* next(unsigned& edge, unsigned last) const override {
        for (; edge <= last; ++edge) {
            if (links[edge]) return links[edge];
        }
        return nullptr;
    }

    void append(unsigned edge, Node* child) override {
        links[edge] = child;
        ++count;
    }

    std::array<Node*, 256> links{};
};

struct Node {
    explicit Node(std::unique_ptr<State> initial = {}) : state(initial.release()) {}
    ~Node() { delete state.load(std::memory_order_relaxed); }

    std::atomic<std::uint64_t> version{0};
    std::atomic<State*> state;
};

std::unique_ptr<State> layout(unsigned count, std::string text, std::optional<Value> value) {
    if (count <= 4) return std::make_unique<Node4>(std::move(text), value);
    if (count <= 16) return std::make_unique<Node16>(std::move(text), value);
    if (count <= 48) return std::make_unique<Node48>(std::move(text), value);
    return std::make_unique<Node256>(std::move(text), value);
}

struct EdgeEdit {
    unsigned label = 256;
    Node* child = nullptr;
};

std::unique_ptr<State> reshape(const State& prior, std::string segment,
                               std::optional<Value> value, EdgeEdit edit = {}) {
    unsigned count = prior.count;
    if (edit.label < 256) {
        count -= prior.get(edit.label) != nullptr;
        count += edit.child != nullptr;
    }
    static constexpr std::array<unsigned, 4> lower_capacity{0, 5, 17, 49};
    count = std::max(count, lower_capacity[static_cast<unsigned>(prior.tier)]);
    auto result = layout(count, std::move(segment), value);
    unsigned label = 0;
    for (; label < 256; ++label) {
        Node* child = prior.next(label, 255);
        if (edit.child && edit.label < label) {
            result->append(edit.label, edit.child);
            edit.child = nullptr;
        }
        if (!child) break;
        if (label == edit.label) {
            if (edit.child) result->append(label, edit.child);
            edit.child = nullptr;
        } else {
            result->append(label, child);
        }
    }
    if (edit.child) result->append(edit.label, edit.child);
    return result;
}

std::unique_ptr<Node> leaf(std::string_view text, Value value) {
    return std::make_unique<Node>(layout(0, std::string(text), value));
}

std::size_t common_bytes(std::string_view a, std::string_view b) {
    std::size_t n = std::min(a.size(), b.size());
    constexpr std::size_t inline_bytes = 8;
    std::size_t inline_count = std::min(n, inline_bytes);
    if (a.substr(0, inline_count) == b.substr(0, inline_count)) return n;
    n = inline_count;
    return static_cast<std::size_t>(std::mismatch(a.begin(), a.begin() + n, b.begin()).first
                                    - a.begin());
}

struct Retired {
    State* state;
    Node* detached;
};

class Shard {
public:
    Shard() {
        for (auto& pin : pins_) pin.store(0, std::memory_order_relaxed);
    }

    ~Shard() {
        std::vector<Node*> remaining;
        if (root.state.load(std::memory_order_relaxed)) remaining.push_back(&root);
        while (!remaining.empty()) {
            Node* node = remaining.back();
            remaining.pop_back();
            if (State* state = node->state.load(std::memory_order_relaxed)) {
                for (unsigned edge = 0; edge < 256; ++edge) {
                    Node* child = state->next(edge, 255);
                    if (!child) break;
                    remaining.push_back(child);
                }
            }
            if (node != &root) delete node;
        }
        for (auto& batch : retired_) reclaim(batch);
    }

    class Pin {
    public:
        explicit Pin(Shard& shard) : shard_(shard) {
            for (;;) {
                auto generation = shard_.epoch_.load();
                slot_ = generation % shard_.pins_.size();
                shard_.pins_[slot_].fetch_add(1);
                if (shard_.epoch_.load() == generation) return;
                shard_.pins_[slot_].fetch_sub(1);
            }
        }

        ~Pin() { shard_.pins_[slot_].fetch_sub(1); }
        Pin(const Pin&) = delete;
        Pin& operator=(const Pin&) = delete;

    private:
        Shard& shard_;
        std::size_t slot_;
    };

    // The writer owns gate. Each change publishes one new immutable state.
    void install(Node& node, std::unique_ptr<State> replacement, Node* detached = nullptr) {
        auto& batch = prepare_retirement();
        stamp.fetch_add(1);
        node.version.fetch_add(1);
        State* previous = node.state.exchange(replacement.release());
        node.version.fetch_add(1);
        stamp.fetch_add(1);
        if (previous) batch.push_back({previous, nullptr});
        if (detached) batch.push_back({nullptr, detached});
    }

    Node root;
    std::mutex gate;
    std::atomic<std::uint64_t> stamp{0};

private:
    static void reclaim(std::vector<Retired>& batch) {
        for (const auto& entry : batch) {
            delete entry.state;
            delete entry.detached;
        }
        batch.clear();
    }

    std::vector<Retired>& prepare_retirement() {
        auto current = epoch_.load();
        auto slot = current % pins_.size();
        auto previous = (slot + pins_.size() - 1) % pins_.size();
        if (retired_[slot].size() + retired_[previous].size() >= 64 &&
            pins_[previous].load() == 0) {
            // Readers in the current epoch started after the preceding batch
            // was unlinked. Delayed entrants must recheck the full epoch.
            reclaim(retired_[previous]);
            epoch_.store(++current);
            slot = current % pins_.size();
        }
        auto& batch = retired_[slot];
        if (batch.capacity() - batch.size() < 2) {
            batch.reserve(std::max<std::size_t>(64, 2 * batch.capacity()));
        }
        return batch;
    }

    std::atomic<std::uint64_t> epoch_{0};
    std::array<std::atomic<unsigned>, 3> pins_;
    std::array<std::vector<Retired>, 3> retired_;
};

State* current(Node& node) { return node.state.load(std::memory_order_relaxed); }

struct ReadMark {
    Node* node;
    std::uint64_t version;

    bool valid() const { return !(version & 1) && node->version.load() == version; }
};

ReadMark mark(Node& node) { return {&node, node.version.load()}; }

struct Stats {
    std::array<std::size_t, 4> nodes{};
    std::size_t entries = 0;
    std::size_t segment_max = 0;
};

class Tree {
public:
    void put(std::string_view key, Value value) {
        auto [index, tail] = route(key);
        Shard& shard = shards_[index];
        std::lock_guard<std::mutex> lock(shard.gate);
        Node* node = &shard.root;
        while (State* state = current(*node)) {
            std::size_t match = common_bytes(state->segment, tail);
            if (match < state->segment.size() && match < tail.size()) {
                split(shard, *node, *state, tail, match, value);
                return;
            }
            consume(tail, match);
            if (tail.empty()) {
                if (state->terminal != value) {
                    shard.install(*node, reshape(*state, state->segment, value));
                }
                return;
            }
            unsigned edge = byte(tail.front());
            consume(tail, 1);
            if (Node* child = state->get(edge)) {
                node = child;
            } else {
                auto new_child = leaf(tail, value);
                shard.install(*node, reshape(*state, state->segment, state->terminal,
                                             {edge, new_child.get()}));
                new_child.release();
                return;
            }
        }
        shard.install(*node, layout(0, std::string(tail), value));
    }

    bool erase(std::string_view key) {
        auto [index, tail] = route(key);
        Shard& shard = shards_[index];
        std::lock_guard<std::mutex> lock(shard.gate);
        Node* node = &shard.root;
        Node* parent = nullptr;
        unsigned incoming = 0;

        while (node) {
            State* state = current(*node);
            if (!state || common_bytes(tail, state->segment) != state->segment.size()) return false;
            consume(tail, state->segment.size());
            if (tail.empty()) {
                if (!state->terminal) return false;
                if (state->count) {
                    remove(shard, *node, *state, std::nullopt);
                } else if (parent) {
                    State* above = current(*parent);
                    remove(shard, *parent, *above, above->terminal, {incoming, nullptr}, node);
                } else {
                    shard.install(*node, nullptr);
                }
                return true;
            }
            parent = node;
            incoming = byte(tail.front());
            consume(tail, 1);
            node = state->get(incoming);
        }
        return false;
    }

    std::optional<Value> get(std::string_view key) {
        auto [index, tail] = route(key);
        Shard& shard = shards_[index];
        std::optional<Value> result;
        for (int attempt = 0; attempt < 3; ++attempt) {
            Shard::Pin pin(shard);
            auto stamp = shard.stamp.load();
            if (!(stamp & 1) && lookup(shard.root, tail, result) &&
                shard.stamp.load() == stamp) return result;
        }
        std::lock_guard<std::mutex> lock(shard.gate);
        lookup(shard.root, tail, result);
        return result;
    }

    void scan(Bound lo, Bound hi, std::vector<Row>& rows) {
        rows.clear();
        if ((hi && hi->empty()) || (lo && hi && *lo >= *hi)) return;

        unsigned first = lo ? route(*lo).first : 0;
        unsigned last = hi ? route(*hi).first - (hi->size() == 1) : 256;
        std::vector<Frame> stack;
        std::string key;
        for (unsigned i = first; i <= last; ++i) {
            Shard& shard = shards_[i];
            std::size_t keep = rows.size();
            {
                Shard::Pin pin(shard);
                if (walk_shard(i, first, last, lo, hi, rows, stack, key)) continue;
            }
            rows.resize(keep);
            std::lock_guard<std::mutex> lock(shard.gate);
            walk_shard(i, first, last, lo, hi, rows, stack, key);
        }
    }

    Stats stats() {
        Stats totals;
        std::vector<Node*> pending;
        for (auto& shard : shards_) {
            std::lock_guard<std::mutex> lock(shard.gate);
            pending.push_back(&shard.root);
            while (!pending.empty()) {
                Node* node = pending.back();
                pending.pop_back();
                State* state = current(*node);
                if (!state) continue;
                ++totals.nodes[static_cast<unsigned>(state->tier)];
                totals.entries += state->terminal.has_value();
                totals.segment_max = std::max(totals.segment_max, state->segment.size());
                for (unsigned edge = 0; edge < 256; ++edge) {
                    Node* child = state->next(edge, 255);
                    if (!child) break;
                    pending.push_back(child);
                }
            }
        }
        return totals;
    }

private:
    struct Frame {
        ReadMark read;
        const State* state;
        Bound lo;
        Bound hi;
        std::size_t length;
        unsigned edge;
        unsigned last;
    };

    static std::pair<unsigned, std::string_view> route(std::string_view key) {
        if (key.empty()) return {0, key};
        return {byte(key.front()) + 1, key.substr(1)};
    }

    static void split(Shard& shard, Node& node, const State& state,
                      std::string_view tail, std::size_t match, Value value) {
        auto prior = std::make_unique<Node>(
            reshape(state, state.segment.substr(match + 1), state.terminal));
        unsigned old_edge = byte(state.segment[match]);
        std::string common(tail.substr(0, match));
        unsigned new_edge = byte(tail[match]);
        auto fresh = leaf(tail.substr(match + 1), value);
        auto branch = layout(2, std::move(common), std::nullopt);
        if (old_edge < new_edge) {
            branch->append(old_edge, prior.get());
            branch->append(new_edge, fresh.get());
        } else {
            branch->append(new_edge, fresh.get());
            branch->append(old_edge, prior.get());
        }
        shard.install(node, std::move(branch));
        fresh.release();
        prior.release();
    }

    static void remove(Shard& shard, Node& node, const State& state,
                       std::optional<Value> value, EdgeEdit edit = {}, Node* detached = nullptr) {
        shard.install(node, reshape(state, state.segment, value, edit), detached);
    }

    static bool lookup(Node& root, std::string_view tail, std::optional<Value>& result) {
        ReadMark read = mark(root);
        result.reset();
        for (;;) {
            if (read.version & 1) return false;
            const State* state = read.node->state.load();
            if (!state || common_bytes(tail, state->segment) != state->segment.size()) {
                return read.valid();
            }
            consume(tail, state->segment.size());
            if (tail.empty()) {
                result = state->terminal;
                return read.valid();
            }
            Node* child = state->get(byte(tail.front()));
            if (!child) return read.valid();
            ReadMark child_read = mark(*child);
            if (!read.valid()) return false;
            read = child_read;
            consume(tail, 1);
        }
    }

    static bool enter(ReadMark read, const ReadMark* parent, Bound lo, Bound hi,
                      std::vector<Row>& rows, std::vector<Frame>& stack, std::string& key) {
        if ((parent && !parent->valid()) || (read.version & 1)) return false;
        const State* state = read.node->state.load();
        if (!state) return read.valid();
        std::string_view segment = state->segment;
        if (lo) {
            int relation = segment.compare(lo->substr(0, segment.size()));
            if (relation < 0) return read.valid();
            if (relation > 0) lo.reset();
            else consume(*lo, segment.size());
        }
        if (hi) {
            int relation = segment.compare(hi->substr(0, segment.size()));
            if (relation > 0) return read.valid();
            if (relation < 0) hi.reset();
            else consume(*hi, segment.size());
            if (hi && hi->empty()) return read.valid();
        }
        key += segment;
        if (state->terminal && (!lo || lo->empty())) rows.emplace_back(key, *state->terminal);
        if (!read.valid()) return false;
        if (state->count) {
            unsigned first = lo && !lo->empty() ? byte(lo->front()) : 0;
            unsigned last = hi ? byte(hi->front()) : 255;
            stack.push_back({read, state, lo, hi, key.size(), first, last});
        }
        return true;
    }

    bool walk_shard(unsigned index, unsigned first, unsigned last, Bound lo, Bound hi,
                    std::vector<Row>& rows, std::vector<Frame>& stack, std::string& key) {
        key.clear();
        stack.clear();
        // With a one-byte exclusive upper bound its entire shard was excluded.
        if (index != first) lo.reset();
        if (index != last || (hi && hi->size() == 1)) hi.reset();
        if (index) {
            key.push_back(symbol(index - 1));
            if (lo) consume(*lo, 1);
            if (hi) consume(*hi, 1);
        }
        if (!enter(mark(shards_[index].root), nullptr, lo, hi, rows, stack, key)) return false;
        while (!stack.empty()) {
            Frame& frame = stack.back();
            if (!frame.read.valid()) return false;
            unsigned edge = frame.edge;
            Node* child = frame.state->next(edge, frame.last);
            if (!child) {
                stack.pop_back();
                continue;
            }
            frame.edge = edge + 1;
            key.resize(frame.length);
            key.push_back(symbol(edge));
            Bound child_lo;
            Bound child_hi;
            if (frame.lo && !frame.lo->empty() && byte(frame.lo->front()) == edge) {
                child_lo = frame.lo->substr(1);
            }
            if (frame.hi && byte(frame.hi->front()) == edge) child_hi = frame.hi->substr(1);
            if (!enter(mark(*child), &frame.read, child_lo, child_hi, rows, stack, key)) {
                return false;
            }
        }
        return true;
    }

    std::array<Shard, 257> shards_;
};

std::string encode(std::string_view key) {
    if (key.empty()) return "-";
    const char digits[] = "0123456789abcdef";
    std::string text;
    text.reserve(key.size() * 2);
    for (char ch : key) {
        text.push_back(digits[byte(ch) >> 4]);
        text.push_back(digits[byte(ch) & 15]);
    }
    return text;
}

unsigned hex_digit(char ch) {
    if (ch >= '0' && ch <= '9') return static_cast<unsigned>(ch - '0');
    if (ch >= 'a' && ch <= 'f') return static_cast<unsigned>(ch - 'a' + 10);
    if (ch >= 'A' && ch <= 'F') return static_cast<unsigned>(ch - 'A' + 10);
    throw std::runtime_error("invalid hex key");
}

std::string decode(std::string_view text) {
    if (text == "-") return {};
    if (text.empty() || text.size() % 2) throw std::runtime_error("invalid hex key");
    std::string key;
    key.reserve(text.size() / 2);
    for (std::size_t i = 0; i < text.size(); i += 2) {
        key.push_back(symbol(16 * hex_digit(text[i]) + hex_digit(text[i + 1])));
    }
    return key;
}

enum class Op { put, get, erase, scan, stats };

struct Command {
    Op op;
    std::string key;
    std::string upper;
    Value value = 0;
    bool lower_open = false;
    bool upper_open = false;
};

Command parse(const std::string& op, std::istringstream& input) {
    Command cmd{};
    std::string a;
    std::string b;
    if (op == "STATS") {
        cmd.op = Op::stats;
    } else {
        if (!(input >> a)) throw std::runtime_error("missing argument");
        if (op == "SCAN") {
            if (!(input >> b)) throw std::runtime_error("missing upper bound");
            cmd.op = Op::scan;
            cmd.lower_open = a == "*";
            cmd.upper_open = b == "*";
            if (!cmd.lower_open) cmd.key = decode(a);
            if (!cmd.upper_open) cmd.upper = decode(b);
        } else {
            cmd.key = decode(a);
            if (op == "PUT") {
                cmd.op = Op::put;
                if (!(input >> b)) throw std::runtime_error("missing value");
                auto parsed = std::from_chars(b.data(), b.data() + b.size(), cmd.value);
                if (parsed.ec != std::errc() || parsed.ptr != b.data() + b.size()) {
                    throw std::runtime_error("invalid signed 64-bit value");
                }
            } else if (op == "GET") {
                cmd.op = Op::get;
            } else if (op == "DEL") {
                cmd.op = Op::erase;
            } else {
                throw std::runtime_error("unknown command");
            }
        }
    }
    if (input >> a) throw std::runtime_error("extra argument");
    return cmd;
}

std::string execute(Tree& tree, const Command& cmd) {
    switch (cmd.op) {
        case Op::put:
            tree.put(cmd.key, cmd.value);
            return "OK";
        case Op::get: {
            auto value = tree.get(cmd.key);
            return value ? "VALUE " + std::to_string(*value) : "MISSING";
        }
        case Op::erase:
            return tree.erase(cmd.key) ? "DELETED" : "MISSING";
        case Op::scan: {
            Bound lo;
            Bound hi;
            if (!cmd.lower_open) lo = cmd.key;
            if (!cmd.upper_open) hi = cmd.upper;
            std::vector<Row> rows;
            tree.scan(lo, hi, rows);
            std::string response = "ROWS";
            for (const auto& row : rows) {
                response += ' ' + encode(row.first) + '=' + std::to_string(row.second);
            }
            return response;
        }
        case Op::stats: {
            Stats stats = tree.stats();
            std::string response = "STATS";
            for (auto n : stats.nodes) response += ' ' + std::to_string(n);
            return response + ' ' + std::to_string(stats.entries) +
                   ' ' + std::to_string(stats.segment_max);
        }
    }
    throw std::logic_error("unknown operation");
}

template <class Function>
void parallel(std::size_t count, Function task) {
    std::vector<std::thread> threads;
    std::vector<std::exception_ptr> errors(count);
    std::atomic<bool> start{false};
    threads.reserve(count);
    auto join = [&] {
        start.store(true, std::memory_order_release);
        for (auto& thread : threads) thread.join();
    };
    try {
        for (std::size_t worker = 0; worker < count; ++worker) {
            threads.emplace_back([&, worker] {
                while (!start.load(std::memory_order_acquire)) std::this_thread::yield();
                try {
                    task(worker);
                } catch (...) {
                    errors[worker] = std::current_exception();
                }
            });
        }
    } catch (...) {
        join();
        throw;
    }
    join();
    for (const auto& error : errors) {
        if (error) std::rethrow_exception(error);
    }
}

int run_case(const char* filename) {
    std::ifstream file(filename);
    if (!file) throw std::runtime_error("cannot open case");
    Tree tree;
    bool in_parallel = false;
    std::vector<std::vector<Command>> workers;
    std::size_t line_number = 0;
    std::string line;
    try {
        while (std::getline(file, line)) {
            ++line_number;
            std::istringstream input(line);
            std::string op;
            if (!(input >> op) || op.front() == '#') continue;
            if (op == "PAR" || op == "THREAD" || op == "END") {
                std::string extra;
                if (input >> extra) throw std::runtime_error("unexpected block argument");
                if (op == "PAR" && !in_parallel) {
                    in_parallel = true;
                } else if (op == "THREAD" && in_parallel &&
                           (workers.empty() || !workers.back().empty())) {
                    workers.emplace_back();
                } else if (op == "END" && in_parallel && !workers.empty() &&
                           !workers.back().empty()) {
                    std::vector<std::vector<std::string>> results(workers.size());
                    parallel(workers.size(), [&](std::size_t i) {
                        auto& output = results[i];
                        output.reserve(workers[i].size());
                        for (const auto& cmd : workers[i]) output.push_back(execute(tree, cmd));
                    });
                    for (const auto& output : results) {
                        for (const auto& response : output) std::cout << response << '\n';
                    }
                    workers.clear();
                    in_parallel = false;
                } else {
                    throw std::runtime_error("invalid parallel block");
                }
            } else {
                Command cmd = parse(op, input);
                if (!in_parallel) {
                    std::cout << execute(tree, cmd) << '\n';
                } else if (workers.empty() || cmd.op == Op::stats) {
                    throw std::runtime_error("command is not allowed here");
                } else {
                    workers.back().push_back(std::move(cmd));
                }
            }
        }
        if (!file.eof()) throw std::runtime_error("case read failed");
        if (in_parallel) throw std::runtime_error("unterminated parallel block");
    } catch (const std::exception& error) {
        throw std::runtime_error("line " + std::to_string(line_number) + ": " + error.what());
    }
    return 0;
}

constexpr std::size_t lanes = 4;
constexpr std::size_t slots = 64;
constexpr std::size_t operations = 31250;
constexpr std::size_t anchor_stride = 8;
constexpr std::size_t scan_width = 9;

struct BenchLane {
    std::array<std::string, slots + 1> steady;
    std::array<std::string, slots> changing;
};

int bench() {
    Tree tree;
    std::array<BenchLane, lanes> inputs;
    for (unsigned lane = 0; lane < lanes; ++lane) {
        std::string base(1, symbol('a' + lane / 2));
        base += "/warehouse/region/namespace/version/";
        base.push_back(symbol('0' + lane));
        for (unsigned slot = 0; slot <= slots; ++slot) {
            auto& input = inputs[lane];
            input.steady[slot] = base + symbol(slot) + symbol(0);
            if (slot < slots) {
                input.changing[slot] = base + symbol(slot) + symbol(1);
                if (slot % anchor_stride == 0) tree.put(input.steady[slot], Value(slot));
            }
        }
    }

    std::array<std::size_t, lanes * 2> completed{};
    const auto start = std::chrono::steady_clock::now();
    parallel(completed.size(), [&](std::size_t worker) {
        const BenchLane& input = inputs[worker % lanes];
        auto& done = completed[worker];
        if (worker < lanes) {
            while (done < operations) {
                std::size_t batch = std::min(slots, (operations - done) / 2);
                for (std::size_t slot = 0; slot < batch; ++slot) {
                    tree.put(input.changing[slot], -1 - Value(slot));
                    ++done;
                }
                for (std::size_t slot = batch; slot != 0; --slot) {
                    if (!tree.erase(input.changing[slot - 1])) return;
                    ++done;
                }
            }
            return;
        }

        std::vector<Row> rows;
        for (; done < operations; ++done) {
            const std::size_t first = (done * 17) % (slots - scan_width + 1);
            const std::size_t last = first + scan_width;
            tree.scan(input.steady[first], input.steady[last], rows);
            std::size_t index = 0;
            bool transient_gap = false;
            for (std::size_t slot = first; slot < last; ++slot) {
                if (slot % anchor_stride == 0) {
                    if (index == rows.size() || rows[index].first != input.steady[slot] ||
                        rows[index++].second != Value(slot)) return;
                }
                if (index < rows.size() && rows[index].first == input.changing[slot]) {
                    if (transient_gap || rows[index++].second != -1 - Value(slot)) return;
                } else {
                    transient_gap = true;
                }
            }
            if (index != rows.size()) return;
        }
    });
    const auto finish = std::chrono::steady_clock::now();

    std::size_t count = 0;
    for (std::size_t n : completed) count += n;
    bool ok = count == operations * completed.size() && tree.stats().entries == lanes * slots / anchor_stride;
    double seconds = std::chrono::duration<double>(finish - start).count();
    std::cout << std::setprecision(9) << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"writers\":4,\"readers\":4,\"ops\":" << count
              << ",\"seconds\":" << seconds << "}\n";
    return ok ? 0 : 1;
}
}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") return run_case(argv[2]);
        if (argc == 2 && std::string_view(argv[1]) == "bench") return bench();
        throw std::runtime_error("usage: artree run CASE | artree bench");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 2;
    }
}
